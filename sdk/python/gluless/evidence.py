import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

from gluless import ir


@dataclass
class Evidence:
    id: str
    kind: str  # "state_observation" | "mutation_action" | "evidence_check"
    claim: Dict[str, Any]
    source: Dict[str, Any]
    observed_at: str
    digest: str
    provenance: Dict[str, str]

# Version of the evidence digest rule, carried in every item's provenance and
# covered by its digest. Format 3 = `evidence_digest` below (IR canonical form,
# "sha256:" prefix, invocation fields in source) plus the `prev` hash chain;
# format 2 had no chain, and records before it carry no marker. verify and
# resume refuse any other format instead of misreading its digests.
EVIDENCE_FORMAT = "3"


def evidence_digest(kind: str, claim: Dict[str, Any], source: Dict[str, Any], provenance: Dict[str, Any]) -> str:
    """'sha256:<hex>' over the IR canonical form (gluless.ir) of the four
    content fields. `observed_at` is not covered: it is when, not what. One
    canonical form for contracts, approvals, plans and evidence, so any of them
    can be re-derived offline by `gluless verify` in either runtime."""
    return ir.digest({"kind": kind, "claim": claim, "source": source, "provenance": provenance})


_DIGEST_PREFIX = "sha256:"


def evidence_id(digest: str) -> str:
    """'evidence:' + the first 16 hex digits of a 'sha256:<64 hex>' digest. A
    digest in any other shape is refused (both runtimes), never trimmed."""
    hexpart = digest[len(_DIGEST_PREFIX):] if isinstance(digest, str) and digest.startswith(_DIGEST_PREFIX) else ""
    if len(hexpart) != 64 or any(c not in "0123456789abcdef" for c in hexpart):
        raise ValueError(f"not a sha256 digest: {digest!r}")
    return f"evidence:{hexpart[:16]}"


# Keys an invocation may add to an evidence source. `utility` and anything else
# are owned by the builder: an invocation can never overwrite them.
INVOCATION_KEYS = frozenset({"step", "inputs", "action", "tokens"})
#: `tokens` is optional: present only when the response reported usage.
INVOCATION_REQUIRED_KEYS = frozenset({"step", "inputs", "action"})


class EvidenceBuilder:
    """
    Builds content-addressed Evidence (see `evidence_digest`). This is an
    integrity digest, not a signature; signing belongs to an external
    EvidenceStore.
    """
    @staticmethod
    def build(
        kind: str,
        claim: Dict[str, Any],
        source_utility: str,
        run_id: str,
        contract_id: str,
        observed_at: Optional[str] = None,
        contract_ref: Optional[str] = None,
        prev: Optional[str] = None,
        invocation: Optional[Dict[str, Any]] = None,
    ) -> Evidence:
        if not observed_at:
            observed_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        source: Dict[str, Any] = {"utility": source_utility}
        if invocation is not None:
            extra = set(invocation) - INVOCATION_KEYS
            if extra:
                raise ValueError(f"invocation keys {sorted(extra)} are reserved or unknown; allowed: {sorted(INVOCATION_KEYS)}")
            # The invocation this evidence stands for: {step, inputs, action}. With it
            # a verifier re-derives `action`, the digest an approval binds to.
            source.update(invocation)
        provenance = {
            "run": run_id,
            "contract": contract_id,
            "evidence_format": EVIDENCE_FORMAT,
        }
        if contract_ref:
            # Content-bound: the digest covers the exact contract (id@sha256) the run executed.
            provenance["contract_ref"] = contract_ref
        if prev:
            # Hash chain: the digest of the run's previous evidence (or its genesis),
            # so dropping, inserting or reordering an item breaks every later digest.
            provenance["prev"] = prev

        digest = evidence_digest(kind, claim, source, provenance)
        ev_id = evidence_id(digest)

        return Evidence(
            id=ev_id,
            kind=kind,
            claim=claim,
            source=source,
            observed_at=observed_at,
            digest=digest,
            provenance=provenance
        )


def ledger_genesis(contract_ref: str, run_id: str) -> str:
    """The `prev` of a run's first evidence: binds the chain to one run of one contract."""
    return ir.digest({"contract": contract_ref, "run": run_id, "ledger": "genesis"})

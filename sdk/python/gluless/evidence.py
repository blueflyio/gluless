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
        evidence_id = f"evidence:{digest.split(':', 1)[1][:16]}"

        return Evidence(
            id=evidence_id,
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

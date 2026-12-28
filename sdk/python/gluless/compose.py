"""Composition by Reference: IR 0.2 composition documents.

A composition document is how an agent assembles a contract from shared,
content-addressed parts instead of copying them:

    {
      "composition_version": "0.2.0",
      "id": "deploy-api",
      "goals":  [{"ref": "goal://deployment.healthy@sha256:<hex>"}],
      "limits": [{"ref": "limit://org.prod-safety@sha256:<hex>"}, {"id": "l9", "action_pattern": "deny *"}],
      "utilities": [ ... inline or {"ref": "utility://..."} ... ],
      "definitions": {"limit://org.prod-safety@sha256:<hex>": {"id": "...", "action_pattern": "..."}}
    }

Resolution replaces every ref with the node it names, taken from the
document's own `definitions` or from a content-addressed store directory
(`<hex>.json`). The node's digest (`gluless.ir.digest`, the same rule every
other GluLess digest uses) must equal the hex in the ref, or resolution fails
closed. The result is an ordinary IR 0.1.0 Contract: the runtime, the
verifier, the conformance suite and the Go runtime are untouched, and the
contract digest is computed over resolved content, so two documents that
reference the same parts produce the same contract identity.

Refs are composition; the contract is the program.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

from gluless import ir
from gluless.models import Contract, EvidencePolicy, EvidenceRequirement, Goal, Limit, Utility

COMPOSITION_VERSION = "0.2.0"
COMPOSITION_SCHEMA_ID = "https://gluless.dev/schema/composition-0.2.0.json"

REF_RE = re.compile(r"^(?P<kind>goal|limit|utility|evidence_requirement)://(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)@sha256:(?P<hex>[0-9a-f]{64})$")
KINDS = {"goal": Goal, "limit": Limit, "utility": Utility, "evidence_requirement": EvidenceRequirement}


class ResolutionError(ValueError):
    """A ref could not be resolved, or resolved to content that does not match its digest.

    `code` is stable within composition 0.2: malformed, not_found, kind_mismatch, digest_mismatch, invalid_node."""

    def __init__(self, message: str, code: str = "malformed") -> None:
        super().__init__(message)
        self.code = code


class Ref(BaseModel):
    """A content-addressed reference to a shared node."""

    model_config = ConfigDict(extra="forbid")
    ref: str = Field(description="'<kind>://<name>@sha256:<hex>' where kind is goal, limit, utility or evidence_requirement.")

    @field_validator("ref")
    @classmethod
    def _well_formed(cls, v: str) -> str:
        if not REF_RE.match(v):
            raise ValueError("ref must be '<goal|limit|utility|evidence_requirement>://<name>@sha256:<64 hex>'")
        return v

    @property
    def kind(self) -> str:
        return REF_RE.match(self.ref).group("kind")  # type: ignore[union-attr]

    @property
    def hex(self) -> str:
        return REF_RE.match(self.ref).group("hex")  # type: ignore[union-attr]


class Composition(BaseModel):
    """IR 0.2 composition document. Resolves to an IR 0.1 Contract."""

    model_config = ConfigDict(extra="forbid")
    composition_version: Literal["0.2.0"] = COMPOSITION_VERSION
    id: str
    goals: List[Union[Goal, Ref]]
    limits: List[Union[Limit, Ref]]
    utilities: List[Union[Utility, Ref]]
    evidence_requirements: List[Union[EvidenceRequirement, Ref]] = Field(default_factory=list)
    evidence_policy: EvidencePolicy = Field(default_factory=EvidencePolicy)
    definitions: Dict[str, Dict[str, Any]] = Field(
        default_factory=dict,
        description="Inline store: ref -> node. Each key must be a well-formed ref whose hex equals the node's digest.",
    )

    @field_validator("definitions")
    @classmethod
    def _keys_are_refs(cls, v: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        for k in v:
            if not REF_RE.match(k):
                raise ValueError(f"definitions key is not a ref: {k!r}")
        return v


def node_ref(kind: str, name: str, node: BaseModel) -> str:
    """The ref that names `node`: '<kind>://<name>@<digest>'."""
    if kind not in KINDS or not isinstance(node, KINDS[kind]):
        raise ResolutionError(f"node is not a {kind}")
    return f"{kind}://{name}@{ir.digest(node)}"


def publish(kind: str, name: str, node: BaseModel, store: Path) -> Tuple[str, Path]:
    """Write `node` to the store under its digest and return (ref, path). Idempotent."""
    ref = node_ref(kind, name, node)
    store.mkdir(parents=True, exist_ok=True)
    path = store / f"{REF_RE.match(ref).group('hex')}.json"  # type: ignore[union-attr]
    path.write_text(ir.canonical_json(node) + "\n", encoding="utf-8")
    return ref, path


def _lookup(ref: Ref, definitions: Dict[str, Dict[str, Any]], store: Optional[Path]) -> Dict[str, Any]:
    if ref.ref in definitions:
        return definitions[ref.ref]
    if store is not None:
        path = store / f"{ref.hex}.json"
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError as e:
                raise ResolutionError(f"{ref.ref}: store file is not JSON ({e.__class__.__name__})", "invalid_node") from e
            if not isinstance(data, dict):
                raise ResolutionError(f"{ref.ref}: store file is not an object", "invalid_node")
            return data
    raise ResolutionError(f"{ref.ref}: not found in definitions" + (f" or store {store}" if store else ""), "not_found")


def _resolve_one(ref: Ref, definitions: Dict[str, Dict[str, Any]], store: Optional[Path]) -> BaseModel:
    raw = _lookup(ref, definitions, store)
    model = KINDS[ref.kind]
    try:
        node = model.model_validate(raw)
    except ValueError as e:
        raise ResolutionError(f"{ref.ref}: content is not a valid {ref.kind} ({e.__class__.__name__})", "invalid_node") from e
    actual = ir.digest(node)
    if actual != f"sha256:{ref.hex}":
        raise ResolutionError(f"{ref.ref}: content digest {actual} does not match the ref", "digest_mismatch")
    return node


def resolve(doc: Composition, store: Optional[Path] = None) -> Tuple[Contract, List[str]]:
    """Resolve every ref and return the IR 0.1 Contract plus the refs resolved, in order.
    Fails closed on a missing ref, a kind mismatch, invalid content or a digest mismatch."""
    resolved: List[str] = []

    def each(items: List[Any], kind: str) -> List[Any]:
        out = []
        for item in items:
            if isinstance(item, Ref):
                if item.kind != kind:
                    raise ResolutionError(f"{item.ref}: a {item.kind} ref cannot appear among {kind}s", "kind_mismatch")
                out.append(_resolve_one(item, doc.definitions, store))
                resolved.append(item.ref)
            else:
                out.append(item)
        return out

    contract = Contract(
        id=doc.id,
        goals=each(doc.goals, "goal"),
        limits=each(doc.limits, "limit"),
        utilities=each(doc.utilities, "utility"),
        evidence_requirements=each(doc.evidence_requirements, "evidence_requirement"),
        evidence_policy=doc.evidence_policy,
    )
    return contract, resolved


def load_composition(text: str) -> Composition:
    try:
        return Composition.model_validate_json(text)
    except ValueError as e:
        raise ResolutionError(f"not a composition {COMPOSITION_VERSION} document ({e.__class__.__name__})", "malformed") from e


def resolve_document(data: Dict[str, Any], store: Optional[Path] = None) -> Tuple[Contract, List[str]]:
    """Validate and resolve an already-decoded composition document."""
    try:
        doc = Composition.model_validate(data)
    except ValueError as e:
        raise ResolutionError(f"not a composition {COMPOSITION_VERSION} document ({e.__class__.__name__})", "malformed") from e
    return resolve(doc, store)

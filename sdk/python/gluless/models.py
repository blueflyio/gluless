"""Canonical GluLess intermediate representation.

This module is the SINGLE hand-authored definition of the IR. Everything else
is derived from it:

    models.py  (Pydantic v2, authored)
        -> api/contract.schema.json  (JSON Schema, generated, drift-gated by
           tests/test_ir_schema.py)

Do not hand-edit `api/contract.schema.json`. Regenerate it with:

    python -m gluless.schema --write

Pydantic was selected because it is already a REQUIRED transitive dependency
(`ag-ui-protocol` requires it) and because it both validates instances and
emits JSON Schema, so one definition serves the Python runtime and the
language-neutral contract the Go/TypeScript SDKs will need.

`extra="forbid"` is deliberate: an unknown key in a serialized IR document is
an error, not a silently dropped field. The IR carries authority decisions; it
must fail closed the way the Limit evaluator does.
"""

from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: Version of the IR *schema* — not of any contract expressed in it.
#: v0.1.0 is FROZEN: tests/test_ir_freeze.py pins the generated schemas. Any
#: change to a model below is a new IR version, never an edit of this one.
IR_VERSION = "0.1.0"

SCHEMA_ID = "https://gluless.dev/schema/contract-0.1.0.json"
APPROVAL_SCHEMA_ID = "https://gluless.dev/schema/approval-0.1.0.json"


class SideEffectType(str, Enum):
    """Declared side-effect class of a Utility. Never inferred from behaviour."""

    NONE = "none"
    READ = "read"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    EXTERNAL_MESSAGE = "external_message"
    FINANCIAL = "financial"
    PRIVILEGE_CHANGE = "privilege_change"
    INFRASTRUCTURE = "infrastructure"
    UNKNOWN = "unknown"


class UtilityType(str, Enum):
    """Execution class of a Utility: how the runtime may use it."""

    READ = "read"
    MUTATION = "mutation"
    STREAM = "stream"


class IRModel(BaseModel):
    """Base for every IR node: strict, no undeclared keys."""

    model_config = ConfigDict(extra="forbid")


class UtilityTransport(IRModel):
    """How a Utility is actually invoked. Populated by an importer, consumed by
    `gluless.bindings.UtilityResolver`."""

    type: str = Field(description="Transport family, e.g. 'openapi', or 'unresolved' for a parser stub.")
    method: str = Field(description="HTTP method, upper-case. Empty for an unresolved stub.")
    path: str = Field(description="Templated request path, e.g. '/city/{name}/sessions'.")
    parameters: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="OpenAPI Parameter Objects, $ref-resolved. Operation-level entries override path-level ones.",
    )
    request_body: Optional[Dict[str, Any]] = Field(
        default=None,
        description="JSON Schema of the request body, or null when the operation declares none.",
    )
    responses: Dict[str, Any] = Field(
        default_factory=dict,
        description="Status code (as a string) -> response JSON Schema, or null when none is declared.",
    )
    servers: List[str] = Field(
        default_factory=list,
        description="Base URLs from the source document, most specific level first (operation, path, document).",
    )
    deprecated: bool = Field(default=False, description="Mirrors the source document's `deprecated` flag.")


class Utility(IRModel):
    """A named, authority-bearing capability. `id` is what a Limit selector targets,
    so it must be unique within a contract; importers fail closed on duplicates."""

    id: str = Field(description="Fully qualified identity: '<namespace>.<resource>.<action>'.")
    name: str = Field(description="Identity without the namespace: '<resource>.<action>'.")
    namespace: str = Field(description="Provider namespace, e.g. 'GasCity'.")
    description: str = Field(description="Human-readable summary. Never used for authority.")
    type: UtilityType
    side_effects: SideEffectType
    transport: UtilityTransport
    auth: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="OpenAPI Security Requirement Objects. An empty list means 'explicitly none'.",
    )
    version: str = Field(default="0.0.0", description="Version of the source document this was imported from.")
    provenance: Dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Where this Utility came from: source_type, source_uri, source_version, "
            "source_digest, operation_id, location. Never used for authority."
        ),
    )
    cost: Optional[int] = Field(
        default=None,
        ge=0,
        description=(
            "Declared spend per invocation, in the integer units the contract's spend budget counts. "
            "Null means undeclared: under a spend budget an undeclared cost fails closed."
        ),
    )


class Goal(IRModel):
    """An outcome that must become true for a run to be satisfied."""

    id: str
    expression: str = Field(
        description=(
            "Goal predicate over observed state, in the goal language: '<path> <op> <literal>' "
            "(==, !=, <, <=, >, >=), 'exists <path>', 'all <path>: <predicate>', joined by 'and' or newlines."
        )
    )
    description: Optional[str] = None
    version: str = "1.0.0"


class Limit(IRModel):
    """An authority rule. Evaluated in declaration order; the last match wins."""

    id: str
    action_pattern: str = Field(
        description=(
            "'allow <selector>' | 'deny <selector>' | 'require approval for <selector>' | "
            "'budget calls <n>' | 'budget wall_time_ms <n>' | 'budget spend <n>'."
        )
    )
    description: Optional[str] = None
    version: str = "1.0.0"


class EvidenceRequirement(IRModel):
    """An assertion that must hold over observed state for a run to be provable."""

    id: str
    assertion: str
    description: Optional[str] = None
    version: str = "1.0.0"


class EvidencePolicy(IRModel):
    """What suffices for completion (Evidence-Backed Completion).

    A run is satisfied only when every Goal is true against state re-observed
    after the last mutation AND every required EvidenceRequirement holds
    against that same observation. Re-observation and binding evidence to the
    contract digest are invariants of the runtime, not policy options.
    """

    required: Optional[List[str]] = Field(
        default=None,
        description="Ids of the EvidenceRequirements that must hold. Null means every declared requirement.",
    )


class Contract(IRModel):
    """The root IR document. Produced by the `.glu` parser, the YAML compiler, or
    assembled from imported Utilities; consumed by the runtime and the resolver."""

    id: str
    goals: List[Goal]
    limits: List[Limit]
    utilities: List[Utility]
    evidence_requirements: List[EvidenceRequirement] = Field(default_factory=list)
    evidence_policy: EvidencePolicy = Field(default_factory=EvidencePolicy)
    ir_version: Literal["0.1.0"] = Field(
        default=IR_VERSION,
        description="Version of the IR schema this document conforms to. Any other value fails closed.",
    )

    @model_validator(mode="after")
    def _identities_are_unique_and_references_resolve(self) -> "Contract":
        for kind, items in (
            ("utility", self.utilities),
            ("goal", self.goals),
            ("limit", self.limits),
            ("evidence requirement", self.evidence_requirements),
        ):
            seen: set = set()
            for item in items:
                if item.id in seen:
                    raise ValueError(f"duplicate {kind} id '{item.id}'")
                seen.add(item.id)
        if self.evidence_policy.required is not None:
            declared = {e.id for e in self.evidence_requirements}
            unknown = [r for r in self.evidence_policy.required if r not in declared]
            if unknown:
                raise ValueError(f"evidence_policy.required names undeclared requirement(s) {unknown}")
        return self


class ApprovalDecision(str, Enum):
    APPROVED = "approved"
    DENIED = "denied"


class Approval(IRModel):
    """A decision bound to one exact contract and one exact action (ABD).

    `contract` is '<id>@sha256:<hex>' of the contract the run executes;
    `action` is the digest of the pending action the runtime reported when it
    stopped with waiting_for_approval. An approval that names any other
    contract or action authorizes nothing. A conversation turn is not an
    approval.
    """

    contract: str = Field(description="'<contract id>@sha256:<hex>' this approval is bound to.")
    action: str = Field(description="'sha256:<hex>' digest of the exact pending action approved or denied.")
    utility: str = Field(description="Utility id of the pending action. Informational; the action digest binds.")
    decision: ApprovalDecision
    approver: str = Field(description="Identity of the human or policy that decided.")
    reason: Optional[str] = None
    ir_version: Literal["0.1.0"] = IR_VERSION

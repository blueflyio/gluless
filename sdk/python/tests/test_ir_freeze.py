"""IR v0.1.0 is the frozen public contract (gate G0).

The generated schemas are pinned by sha256. The drift gate
(tests/test_ir_schema.py) proves the files match models.py; this file proves
models.py has not changed under a version that was already published. If this
fails, the change is a new IR version: bump IR_VERSION and the schema $ids,
re-pin here, and record the change in docs/gluless-specification.md. Never
re-pin 0.1.0.
"""

import hashlib

import pytest
from pydantic import ValidationError

from gluless import ir
from gluless import schema as ir_schema
from gluless.models import (
    IR_VERSION,
    Approval,
    ApprovalDecision,
    Contract,
    EvidencePolicy,
    EvidenceRequirement,
    Goal,
    Limit,
)

FROZEN = {
    "0.1.0": {
        "api/contract.schema.json": "e182b28b80f92a183dc05818d9d1cde6cce8b74b276e5006cb6e15b90cc0e151",
        "api/approval.schema.json": "8d196ca51394d49b6d854b509cded552f9b211459fdc6c1cccf7a121eaf885af",
    }
}


@pytest.mark.parametrize("relpath", sorted(FROZEN["0.1.0"]))
def test_published_schema_is_frozen(relpath):
    assert IR_VERSION in FROZEN, f"IR {IR_VERSION} has no pinned schema; pin it before publishing"
    data = ir_schema.schema_path(relpath).read_bytes()
    assert hashlib.sha256(data).hexdigest() == FROZEN[IR_VERSION][relpath], (
        f"{relpath} changed under frozen IR {IR_VERSION}; a schema change is a new IR version"
    )


def test_schema_ids_carry_the_ir_version():
    for model_schema in (ir_schema.build_schema(), ir_schema.build_approval_schema()):
        assert model_schema["$id"].endswith(f"-{IR_VERSION}.json")


def _contract(**kw) -> Contract:
    base = {"id": "c", "goals": [{"id": "g", "expression": "x == 1"}], "limits": [], "utilities": []}
    base.update(kw)
    return Contract.model_validate(base)


def test_unknown_ir_version_fails_closed():
    with pytest.raises(ValidationError):
        _contract(ir_version="0.2.0")


@pytest.mark.parametrize(
    "field,items",
    [
        ("goals", [{"id": "g", "expression": "x == 1"}, {"id": "g", "expression": "y == 1"}]),
        ("limits", [{"id": "l", "action_pattern": "deny *"}, {"id": "l", "action_pattern": "allow *"}]),
        ("evidence_requirements", [{"id": "e", "assertion": "a"}, {"id": "e", "assertion": "b"}]),
    ],
)
def test_duplicate_identity_fails_closed(field, items):
    with pytest.raises(ValidationError, match="duplicate"):
        _contract(**{field: items})


def test_evidence_policy_defaults_to_every_requirement():
    c = _contract()
    assert c.evidence_policy == EvidencePolicy(required=None)


def test_evidence_policy_cannot_name_an_undeclared_requirement():
    with pytest.raises(ValidationError, match="undeclared"):
        _contract(
            evidence_requirements=[{"id": "e1", "assertion": "exists x"}],
            evidence_policy={"required": ["e2"]},
        )


def test_evidence_policy_is_part_of_the_contract_digest():
    reqs = [EvidenceRequirement(id="e1", assertion="exists x"), EvidenceRequirement(id="e2", assertion="exists y")]
    a = Contract(id="c", goals=[Goal(id="g", expression="x == 1")], limits=[Limit(id="l", action_pattern="deny *")],
                 utilities=[], evidence_requirements=reqs)
    b = a.model_copy(update={"evidence_policy": EvidencePolicy(required=["e1"])})
    assert ir.digest(a) != ir.digest(b)


def test_approval_round_trips_and_rejects_unknown_keys():
    a = Approval(contract="c@sha256:" + "0" * 64, action="sha256:" + "1" * 64, utility="X.y.kill",
                 decision=ApprovalDecision.APPROVED, approver="thomas")
    assert Approval.model_validate_json(ir.canonical_json(a)) == a
    with pytest.raises(ValidationError):
        Approval.model_validate({**a.model_dump(mode="json"), "scope": "everything"})

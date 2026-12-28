"""Composition by Reference resolves to the frozen IR 0.1 and binds content by digest."""
import json

import pytest

from gluless import compose, ir
from gluless.cli import main
from gluless.models import Goal, Limit, SideEffectType, Utility, UtilityTransport, UtilityType

LIMITS = [Limit(id="deny-all", action_pattern="deny *"), Limit(id="allow-list", action_pattern="allow Svc.services.list")]
GOAL = Goal(id="healthy", expression="services.api.status == healthy")
UTIL = Utility(id="Svc.services.list", name="services.list", namespace="Svc", description="", type=UtilityType.READ,
               side_effects=SideEffectType.READ, transport=UtilityTransport(type="openapi", method="GET", path="/services"))


def _doc(store, goal_ref, limit_refs, definitions=None):
    return compose.Composition.model_validate({
        "composition_version": "0.2.0", "id": "c",
        "goals": [{"ref": goal_ref}],
        "limits": [{"ref": r} for r in limit_refs],
        "utilities": [UTIL.model_dump(mode="json")],
        "definitions": definitions or {},
    })


def test_resolve_from_store_gives_the_same_digest_as_inline(tmp_path):
    g_ref, _ = compose.publish("goal", "deployment.healthy", GOAL, tmp_path)
    l_refs = [compose.publish("limit", f"org.{lim.id}", lim, tmp_path)[0] for lim in LIMITS]
    contract, resolved = compose.resolve(_doc(tmp_path, g_ref, l_refs), store=tmp_path)
    assert resolved == [g_ref, *l_refs]
    inline = compose.Composition.model_validate({"id": "c", "goals": [GOAL.model_dump(mode="json")],
                                                 "limits": [lim.model_dump(mode="json") for lim in LIMITS],
                                                 "utilities": [UTIL.model_dump(mode="json")]})
    assert ir.digest(contract) == ir.digest(compose.resolve(inline)[0])
    assert contract.ir_version == "0.1.0"


def test_definitions_in_the_document_resolve_without_a_store():
    g_ref = compose.node_ref("goal", "healthy", GOAL)
    l_ref = compose.node_ref("limit", "deny", LIMITS[0])
    doc = _doc(None, g_ref, [l_ref], {g_ref: GOAL.model_dump(mode="json"), l_ref: LIMITS[0].model_dump(mode="json")})
    contract, _ = compose.resolve(doc)
    assert [lim.id for lim in contract.limits] == ["deny-all"]


def test_tampered_content_fails_closed(tmp_path):
    l_ref, path = compose.publish("limit", "org.deny", LIMITS[0], tmp_path)
    data = json.loads(path.read_text())
    data["action_pattern"] = "allow *"
    path.write_text(json.dumps(data))
    g_ref = compose.node_ref("goal", "healthy", GOAL)
    doc = _doc(tmp_path, g_ref, [l_ref], {g_ref: GOAL.model_dump(mode="json")})
    with pytest.raises(compose.ResolutionError, match="digest .* does not match"):
        compose.resolve(doc, store=tmp_path)


def test_kind_mismatch_and_missing_fail_closed(tmp_path):
    l_ref, _ = compose.publish("limit", "org.deny", LIMITS[0], tmp_path)
    wrong_kind = l_ref.replace("limit://", "goal://")
    with pytest.raises(compose.ResolutionError):
        compose.resolve(_doc(tmp_path, wrong_kind, []), store=tmp_path)
    missing = "limit://nope@sha256:" + "0" * 64
    with pytest.raises(compose.ResolutionError, match="not found"):
        compose.resolve(_doc(tmp_path, compose.node_ref("goal", "h", GOAL), [missing],
                             {compose.node_ref("goal", "h", GOAL): GOAL.model_dump(mode="json")}), store=tmp_path)


def test_malformed_ref_is_rejected_at_parse():
    with pytest.raises(ValueError):
        compose.Composition.model_validate({"id": "c", "goals": [{"ref": "limit://x@sha1:abc"}], "limits": [], "utilities": []})
    with pytest.raises(ValueError):
        compose.Composition.model_validate({"id": "c", "goals": [], "limits": [], "utilities": [], "extra": 1})


def test_cli_publish_then_resolve(tmp_path, capsys):
    node = tmp_path / "limit.json"
    node.write_text(LIMITS[0].model_dump_json())
    store = tmp_path / "refs"
    assert main(["publish", "--kind", "limit", "--name", "org.deny-all", "--node", str(node), "--refs", str(store)]) == 0
    ref = [line for line in capsys.readouterr().out.splitlines() if line.startswith("REF=")][0][4:]
    g_ref = compose.node_ref("goal", "healthy", GOAL)
    doc = tmp_path / "doc.json"
    doc.write_text(json.dumps({"id": "c", "goals": [{"ref": g_ref}], "limits": [{"ref": ref}],
                               "utilities": [UTIL.model_dump(mode="json")],
                               "definitions": {g_ref: GOAL.model_dump(mode="json")}}))
    out = tmp_path / "contract.json"
    assert main(["resolve", "--document", str(doc), "--refs", str(store), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "RESOLVE=PASS refs=2" in text and "CONTRACT_REF=c@sha256:" in text
    assert ir.load_contract(out.read_text()).limits[0].action_pattern == "deny *"
    # the resolved file is a plain IR 0.1 contract the rest of the toolchain accepts
    assert ir.load_contract(out.read_text()).ir_version == "0.1.0"

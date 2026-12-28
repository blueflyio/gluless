"""The .glu text is a projection of the IR: exact inside the grammar's subset, named losses outside it."""
from pathlib import Path

import pytest

from gluless import ir, render
from gluless.cli import main
from gluless.models import Contract
from gluless.parser import parse, parse_file

PACK = Path(__file__).resolve().parents[3] / "pack" / "assets" / "contracts"
GLU = sorted(PACK.glob("*.glu"))


@pytest.mark.parametrize("path", GLU, ids=[p.stem for p in GLU])
def test_pack_contracts_roundtrip_exactly(path):
    c = parse_file(str(path))
    text, exact, again = render.roundtrip(c)
    assert exact, render.losses(c)
    assert render.render(again) == text  # idempotent
    assert render.losses(c) == []


def test_bound_contract_is_a_projection_with_named_losses():
    c = Contract.model_validate({
        "id": "x", "goals": [{"id": "g", "expression": "a.b == 1"}],
        "limits": [{"id": "deny-all", "action_pattern": "deny *"}],
        "utilities": [{"id": "Svc.read", "name": "read", "namespace": "Svc", "description": "", "type": "read", "side_effects": "read",
                       "transport": {"type": "openapi", "method": "GET", "path": "/s"}}],
        "evidence_requirements": [{"id": "e0", "assertion": "exists a"}], "evidence_policy": {"required": ["e0"]},
    })
    text, exact, again = render.roundtrip(c)
    assert not exact and again is not None
    reasons = render.losses(c)
    assert any("contract id 'x' differs" in r for r in reasons)
    assert any("limit 'deny-all'" in r for r in reasons)
    assert any("utility Svc.read: binding" in r for r in reasons)
    assert any("evidence 'e0'" in r for r in reasons)
    assert any("evidence_policy.required" in r for r in reasons)
    # the projection still parses and keeps the authority text
    assert [lim.action_pattern for lim in parse(text).limits] == ["deny *"]


def test_cli_check_and_out(tmp_path, capsys):
    c = parse_file(str(GLU[0]))
    src = tmp_path / "c.json"
    src.write_text(ir.dump_contract(c))
    out = tmp_path / "c.glu"
    assert main(["render", "--contract", str(src), "--out", str(out), "--check"]) == 0
    text = capsys.readouterr().out
    assert "ROUNDTRIP=EXACT" in text and f"WROTE {out}" in text
    assert ir.digest(parse_file(str(out))) == ir.digest(c)
    bound = tmp_path / "b.json"
    bound.write_text(ir.dump_contract(Contract.model_validate({**c.model_dump(mode="json"), "id": "other"})))
    assert main(["render", "--contract", str(bound), "--check"]) == 2
    assert "ROUNDTRIP=PROJECTION" in capsys.readouterr().out

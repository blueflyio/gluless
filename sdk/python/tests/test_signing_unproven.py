"""Runtime identity (did:key attestations) and the UNPROVEN marker."""
import json

import pytest

from gluless import signing
from gluless.cli import main
from gluless.limits import EFFECT_UNPROVEN, LimitEvaluator, LimitRuleError
from gluless.models import Contract
from gluless.surface import surface
from gluless.verify import verify

SEED = bytes(range(32))


def test_did_key_roundtrip_and_known_vector():
    signer = signing.Signer(SEED)
    assert signer.did.startswith("did:key:z6Mk")
    assert signing.public_key_from_did(signer.did) == signing.public_key_from_did(signing.did_from_public_key(signing.public_key_from_did(signer.did)))
    # RFC 8032 test vector 1: seed 9d61...7f60 -> public d75a...a2f1a
    pk = signing.public_key_from_did(signing.Signer(bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")).did)
    assert pk.hex() == "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"


def test_attestation_binds_contract_run_head_status():
    signer = signing.Signer(SEED)
    att = signer.attest("c@sha256:" + "a" * 64, "run-1", "sha256:" + "b" * 64, "satisfied")
    assert signing.verify_attestation(att, "c@sha256:" + "a" * 64, "run-1", "sha256:" + "b" * 64, "satisfied") == signer.did
    with pytest.raises(signing.SigningError, match="does not name this record"):
        signing.verify_attestation(att, "c@sha256:" + "a" * 64, "run-1", "sha256:" + "c" * 64, "satisfied")
    bad = dict(att, signature=att["signature"][:-2] + ("AA" if not att["signature"].endswith("AA") else "BB"))
    with pytest.raises(signing.SigningError, match="does not verify"):
        signing.verify_attestation(bad, "c@sha256:" + "a" * 64, "run-1", "sha256:" + "b" * 64, "satisfied")
    with pytest.raises(signing.SigningError):
        signing.verify_attestation({**att, "extra": 1}, "c@sha256:" + "a" * 64, "run-1", "sha256:" + "b" * 64, "satisfied")


def test_keygen_writes_private_seed_and_prints_did(tmp_path, capsys):
    out = tmp_path / "keys" / "runtime.seed"
    assert main(["keygen", "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "SIGNER=did:key:z6Mk" in text and out.stat().st_size == 32
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    assert main(["keygen", "--out", str(out)]) != 0  # never overwrite


def _contract(limits, goal="services.api.status == healthy"):
    return Contract.model_validate({
        "id": "u", "goals": [{"id": "g", "expression": goal}],
        "limits": [{"id": f"l{i}", "action_pattern": a} for i, a in enumerate(limits)],
        "utilities": [
            {"id": "Svc.read", "name": "read", "namespace": "Svc", "description": "", "type": "read", "side_effects": "read",
             "transport": {"type": "openapi", "method": "GET", "path": "/s"}},
            {"id": "Svc.restart", "name": "restart", "namespace": "Svc", "description": "", "type": "mutation", "side_effects": "update",
             "transport": {"type": "openapi", "method": "POST", "path": "/s/restart"}},
        ],
    })


def test_unproven_rule_marks_utility_and_surface_reports_it():
    c = _contract(["allow *", "unproven Svc.restart"])
    assert LimitEvaluator(c).evaluate(c.utilities[1]).effect == EFFECT_UNPROVEN
    text = "\n".join(surface(c).lines())
    assert "unproven=1" in text and "UNPROVEN autonomous execution refused: 1 utility(ies)" in text
    assert "UNPROVEN (1)" in text and "AUTONOMOUS_MUTATIONS=0" in text
    with pytest.raises(LimitRuleError):
        LimitEvaluator.parse_rule("unproven not a selector!")


def test_unproven_goal_reported_by_surface_and_verify():
    c = _contract(["allow *"], goal="unproven services.api.status == healthy")
    text = "\n".join(surface(c).lines())
    assert "UNPROVEN autonomous execution refused: 1 goal(s)" in text
    rep = verify(c, {"run_id": "r", "contract_ref": "x", "status": "satisfied", "evidence": []})
    assert "UNPROVEN" in rep.failed


def test_verify_signature_check_absent_signed_required(tmp_path):
    c = _contract(["allow *"])
    rep = verify(c, {"run_id": "r", "contract_ref": "x", "status": "blocked", "evidence": []})
    assert ("SIGNATURE" in rep.failed) is False
    rep = verify(c, {"run_id": "r", "contract_ref": "x", "status": "blocked", "evidence": []}, signer="did:key:z6MkanyoneAtAll")
    assert "SIGNATURE" in rep.failed
    # CLI threads --signer
    cpath, rpath = tmp_path / "c.json", tmp_path / "r.json"
    from gluless import ir
    cpath.write_text(ir.dump_contract(c))
    rpath.write_text(json.dumps({"run_id": "r", "contract_ref": "x", "status": "blocked", "evidence": []}))
    assert main(["verify", "--contract", str(cpath), "--record", str(rpath), "--signer", "did:key:z6MkanyoneAtAll"]) == 1

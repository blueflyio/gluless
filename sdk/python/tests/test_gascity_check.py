"""The gluless-prove check under Gas City's Formula v2 check contract."""

import json
import stat
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from gluless import cli, gascity_check
from gluless.models import EvidencePolicy
from gluless.parser import parse

REPO_ROOT = Path(__file__).resolve().parents[3]
PACK_ROOT = REPO_ROOT / "pack"
CONTRACT = PACK_ROOT / "assets" / "contracts" / "services-healthy.glu"
OPENAPI = REPO_ROOT / "api" / "openapi.yaml"


def fake_bd(tmp_path: Path, metadata=None, exit_code=0) -> Path:
    """A `bd` that answers `bd show <id> --json` the way Gas City's bd does."""
    rows = json.dumps([{"id": "x-1", "metadata": metadata or {}}])
    script = tmp_path / "bd"
    script.write_text(
        f"#!{sys.executable}\nimport sys\n"
        f"assert sys.argv[1:] == ['show', 'x-1', '--json'], sys.argv\n"
        f"sys.stdout.write({rows!r})\nsys.exit({exit_code})\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


@pytest.fixture
def bd_on_path(tmp_path, monkeypatch):
    def install(metadata=None, exit_code=0):
        fake_bd(tmp_path, metadata, exit_code)
        monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

    return install


def test_no_base_url_never_proves_against_the_mock(capsys):
    # A mock verdict is not acceptance evidence: without a base_url the check
    # cannot run as configured (Formula v2 exit 78), it never says PROVEN=YES.
    assert gascity_check.main(PACK_ROOT, environ={}) == gascity_check.EX_CONFIG
    captured = capsys.readouterr()
    assert "PROVEN=YES" not in captured.out
    assert "base_url" in captured.err


def test_env_inputs_with_pack_defaults_prove_against_an_explicit_api(capsys):
    base_url, server, _ = cli._start_mock()
    try:
        assert gascity_check.main(PACK_ROOT, environ={cli.ENV_BASE_URL: base_url}) == 0
    finally:
        server.shutdown()
    assert "PROVEN=YES" in capsys.readouterr().out


def test_bead_metadata_is_the_input_under_gas_city(bd_on_path, capsys):
    base_url, server, _ = cli._start_mock()
    bd_on_path({"gluless.contract": str(CONTRACT), "gluless.openapi": str(OPENAPI), "gluless.base_url": base_url})
    # Operator env is ignored once a bead is being judged: the sandbox never passes it.
    environ = {"GC_BEAD_ID": "x-1", "GLULESS_CONTRACT": "/nonexistent.glu"}
    try:
        assert gascity_check.main(PACK_ROOT, environ=environ) == 0
    finally:
        server.shutdown()
    assert "PROVEN=YES" in capsys.readouterr().out


def test_bead_store_unreachable_is_an_infrastructure_outcome(bd_on_path):
    bd_on_path(exit_code=1)
    assert gascity_check.main(PACK_ROOT, environ={"GC_BEAD_ID": "x-1"}) == gascity_check.EX_TEMPFAIL


def test_missing_bd_is_an_infrastructure_outcome(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert gascity_check.main(PACK_ROOT, environ={"GC_BEAD_ID": "x-1"}) == gascity_check.EX_TEMPFAIL


def test_unreachable_api_is_an_infrastructure_outcome():
    environ = {cli.ENV_BASE_URL: "http://127.0.0.1:9/v0"}
    assert gascity_check.main(PACK_ROOT, environ=environ) == cli.EX_TEMPFAIL


def test_unavailable_api_is_an_infrastructure_outcome():
    class Unavailable(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(503)
            self.end_headers()

        def log_message(self, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Unavailable)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        environ = {cli.ENV_BASE_URL: f"http://127.0.0.1:{server.server_port}/v0"}
        assert gascity_check.main(PACK_ROOT, environ=environ) == cli.EX_TEMPFAIL
    finally:
        server.shutdown()


def test_a_pack_outside_a_checkout_needs_the_openapi_var(tmp_path, capsys):
    pack = tmp_path / "pack"
    (pack / "assets" / "contracts").mkdir(parents=True)
    assert gascity_check.main(pack, environ={}) == gascity_check.EX_CONFIG
    assert "openapi" in capsys.readouterr().err


def test_binding_keeps_the_evidence_policy():
    parsed = parse(CONTRACT.read_text())
    first = parsed.evidence_requirements[0].id
    contract = parsed.model_copy(update={"evidence_policy": EvidencePolicy(required=[first])})
    bound = cli._bind_utilities(contract, OPENAPI)
    assert bound.evidence_policy.required == [first]
    assert bound.ir_version == contract.ir_version

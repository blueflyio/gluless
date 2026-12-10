"""CLI prove path for README ServicesHealthy against mock OpenAPI."""

from pathlib import Path

import pytest

from gluless.cli import main

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = REPO_ROOT / "pack" / "assets" / "contracts" / "services-healthy.glu"
OPENAPI = REPO_ROOT / "api" / "openapi.yaml"


def test_cli_prove_services_healthy_mock(capsys):
    code = main(
        [
            "prove",
            "--contract",
            str(CONTRACT),
            "--openapi",
            str(OPENAPI),
            "--mock",
        ]
    )
    captured = capsys.readouterr().out
    assert code == 0
    assert "PARSE=PASS" in captured
    assert "AUTHORIZE=PASS" in captured
    assert "HTTP_EXECUTION=PASS" in captured
    assert "GOAL_EVALUATION=PASS" in captured
    assert "PROVEN=YES" in captured


# --- the prover runs through the runtime: generic state, never mutates -------

import json  # noqa: E402
import threading  # noqa: E402
from http.server import BaseHTTPRequestHandler, HTTPServer  # noqa: E402

from gluless.cli import EX_CONFIG, EX_TEMPFAIL  # noqa: E402
from gluless.parser import ParseError, parse  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
SUPERVISOR = REPO_ROOT / "pack" / "assets" / "contracts" / "supervisor-healthy.glu"


class Supervisor:
    """/health and /openapi.json the way a Gas City supervisor serves them."""

    def __init__(self, health, spec=None):
        self.calls = []
        spec = spec or (FIXTURES / "gascity-openapi.subset.json").read_bytes()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, body: bytes):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                outer.calls.append(f"GET {self.path}")
                if self.path == "/openapi.json":
                    return self._send(spec)
                if self.path == "/health":
                    return self._send(json.dumps(health).encode())
                self.send_response(404)
                self.end_headers()

            def do_POST(self):  # noqa: N802
                outer.calls.append(f"POST {self.path}")
                self.send_response(500)
                self.end_headers()

            def log_message(self, *args):
                return

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()


HEALTHY = {"status": "ok", "version": "1.6.0", "uptime_sec": 10, "cities_total": 1, "cities_running": 1}


def _prove_supervisor(sup):
    return main(["prove", "--contract", str(SUPERVISOR), "--openapi", f"{sup.url}/openapi.json", "--base-url", sup.url])


def test_supervisor_contract_proves_against_the_live_openapi(capsys):
    with Supervisor(HEALTHY) as sup:
        assert _prove_supervisor(sup) == 0
    out = capsys.readouterr().out
    assert "PROVEN=YES" in out and "RESPONSE_VALIDATION=PASS" in out
    assert sup.calls == ["GET /openapi.json", "GET /health"]


def test_an_unmet_goal_is_not_yet_and_nothing_is_mutated(capsys):
    with Supervisor({**HEALTHY, "cities_running": 0}) as sup:
        assert _prove_supervisor(sup) == 1
    assert "GOAL_EVALUATION=FAIL" in capsys.readouterr().out
    assert sup.calls == ["GET /openapi.json", "GET /health"]


def test_schema_valid_without_a_declared_schema_is_not_proven(capsys):
    # `response.schema valid` cannot be evaluated when the OpenAPI declares no
    # body schema; an unevaluable assertion fails closed instead of passing on 200.
    spec = json.loads((FIXTURES / "gascity-openapi.subset.json").read_text())
    spec["paths"]["/health"]["get"]["responses"]["200"].pop("content")
    with Supervisor({"anything": 1, "status": "ok", "cities_running": 1}, json.dumps(spec).encode()) as sup:
        assert _prove_supervisor(sup) == 1
    out = capsys.readouterr().out
    assert "PROVEN=YES" not in out
    assert "EVIDENCE" in out and "FAIL (response.schema valid)" in out


def test_a_schema_violation_is_not_proven(capsys):
    with Supervisor({"status": "ok"}) as sup:
        assert _prove_supervisor(sup) == 1


def test_an_unreachable_openapi_is_an_infrastructure_outcome(capsys):
    code = main(["prove", "--contract", str(SUPERVISOR), "--openapi", "http://127.0.0.1:9/openapi.json", "--base-url", "http://127.0.0.1:9"])
    assert code == EX_TEMPFAIL


def test_an_empty_base_url_never_falls_back_to_the_mock(capsys):
    assert main(["prove", "--contract", str(CONTRACT), "--openapi", str(OPENAPI)]) == EX_CONFIG
    assert "PROVEN=YES" not in capsys.readouterr().out


def test_inputs_must_be_an_object_of_objects(capsys):
    assert main(["prove", "--contract", str(CONTRACT), "--openapi", str(OPENAPI), "--inputs", "[1]", "--mock"]) == EX_CONFIG


def test_goal_lines_may_use_the_whole_goal_language():
    contract = parse(CONTRACT.read_text())
    assert contract.goals[0].expression == "all services: status == healthy"


def test_a_section_header_is_never_a_goal_line():
    with pytest.raises(ParseError):
        parse("goal G {\n    target:\n        limits:\n}\n")


def test_an_unrecognised_evidence_assertion_is_never_proven(tmp_path, capsys):
    """An evidence line the goal language cannot read fails prove; it never passes on a 200."""
    source = CONTRACT.read_text().replace("exists services", "customers are happy")
    assert "customers are happy" in source
    contract = tmp_path / "unknown-evidence.glu"
    contract.write_text(source)
    code = main(["prove", "--contract", str(contract), "--openapi", str(OPENAPI), "--mock"])
    out = capsys.readouterr().out
    assert code != 0
    assert "PROVEN=YES" not in out
    assert "PARSE=FAIL evidence.unparseable" in out
    assert "HTTP_EXECUTION" not in out

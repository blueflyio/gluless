"""GluLess CLI — prove a Goal under Limits via typed Utilities, and verify the proof offline.

Contract path, OpenAPI path, and base URL come from argv or environment
variables only. Callers must not interpolate bead titles or formula vars into
`sh -c`.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from uuid import uuid4

from gluless import ir, validate
from gluless import verify as offline
from gluless.importers.openapi import OpenAPIImporter
from gluless.models import Contract, Utility
from gluless.parser import parse_file
from gluless.runstore import FileRunStore
from gluless.runtime import GluLessRuntime

ENV_CONTRACT = "GLULESS_CONTRACT"
ENV_OPENAPI = "GLULESS_OPENAPI"
ENV_BASE_URL = "GLULESS_BASE_URL"
ENV_INPUTS = "GLULESS_INPUTS"
ENV_RECORD = "GLULESS_RECORD"

#: sysexits EX_TEMPFAIL. The API could not be reached, so there is no verdict.
#: Gas City's Formula v2 check lane re-runs this without spending an attempt.
EX_TEMPFAIL = 75
# Formula v2: the check cannot run as configured; no attempt is spent.
EX_CONFIG = 78
#: Statuses that mean the API was not there to answer, not that it said no.
_UNAVAILABLE = (502, 503, 504)


class _AllHealthyHandler(BaseHTTPRequestHandler):
    """Minimal Monitoring mock: GET /v0/services returns all-healthy services."""

    def do_GET(self) -> None:  # noqa: N802
        if self.path.rstrip("/") in ("/v0/services", "/services"):
            body = json.dumps(
                [
                    {"name": "auth-service", "status": "healthy", "version": "v1.2.0", "instances": 3},
                    {"name": "api-gateway", "status": "healthy", "version": "v2.0.4", "instances": 2},
                ]
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        return


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _start_mock() -> Tuple[str, HTTPServer, threading.Thread]:
    port = _free_port()
    server = HTTPServer(("127.0.0.1", port), _AllHealthyHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return f"http://127.0.0.1:{port}/v0", server, thread


class SourceUnavailableError(Exception):
    """The OpenAPI document could not be fetched: no verdict is possible."""


def _read_openapi(source: str) -> str:
    """A file path, or an http(s) URL such as the API's own /openapi.json."""
    if source.startswith(("http://", "https://")):
        try:
            with urllib.request.urlopen(source, timeout=30) as response:  # noqa: S310 (http(s) checked above)
                return response.read().decode("utf-8")
        except (OSError, ValueError) as e:
            raise SourceUnavailableError(f"{source}: {e.__class__.__name__}") from e
    return Path(source).read_text(encoding="utf-8")


def _bind_utilities(contract: Contract, openapi: Any, offline_only: bool = False) -> Contract:
    if offline_only and str(openapi).startswith(("http://", "https://")):
        raise SystemExit("PARSE=FAIL verify is offline: pass the OpenAPI document as a local file")
    spec = _read_openapi(str(openapi))
    available = {u.id: u for u in OpenAPIImporter().import_spec(spec)}
    bound: List[Utility] = []
    missing: List[str] = []
    for stub in contract.utilities:
        resolved = available.get(stub.id)
        if resolved is None:
            missing.append(stub.id)
        else:
            bound.append(resolved)
    if missing:
        raise SystemExit(f"PARSE=FAIL utilities not in OpenAPI: {', '.join(missing)}")
    return contract.model_copy(update={"utilities": bound})


def _observed_state(contract: Contract) -> Callable[[str, Any], Dict[str, Any]]:
    """World state from an observation: an object body is the state; any other
    body is placed under the Utility's resource path (Monitoring.services.list
    -> {"services": [...]}), so goals such as 'all services: status == healthy'
    can read it."""
    names = {u.id: u.name for u in contract.utilities}

    def transform(utility_id: str, body: Any) -> Dict[str, Any]:
        if isinstance(body, dict):
            return body
        resource = names.get(utility_id, utility_id).rsplit(".", 1)[0].split(".")
        state: Dict[str, Any] = {resource[-1]: body}
        for segment in reversed(resource[:-1]):
            state = {segment: state}
        return state

    return transform


def prove(
    contract_path: Path,
    openapi_path: Any,
    base_url: Optional[str],
    use_mock: bool,
    inputs: Optional[Dict[str, Dict[str, Any]]] = None,
    record_dir: Optional[Path] = None,
) -> int:
    """Observe once and judge the Goals, through the runtime. Never mutates:
    with max_steps=0 the runtime stops before proposing any action."""
    try:
        contract = _bind_utilities(parse_file(str(contract_path)), openapi_path)
    except SourceUnavailableError as e:
        print(f"PARSE=BLIND openapi unavailable: {e}")
        return EX_TEMPFAIL
    violations = validate.validate(contract)
    if violations:
        for v in violations:
            print(f"PARSE=FAIL {v.code}: {v.message}")
        return 1
    print("PARSE=PASS")

    server = None
    if use_mock or not base_url:
        base_url, server, _ = _start_mock()
        print(f"MOCK_BASE_URL={base_url}")
    try:
        runtime = GluLessRuntime(contract, run_id=f"prove-{uuid4().hex[:8]}")
        result = runtime.execute_contract(
            {},
            server_url=base_url,
            utility_inputs=inputs or {},
            response_transformer=_observed_state(contract),
            max_steps=0,
            run_store=FileRunStore(str(record_dir)) if record_dir else None,
        )
    finally:
        if server is not None:
            server.shutdown()

    for decision in result.limit_decisions:
        print(f"AUTHORIZE {decision['utility']} -> {decision['effect']} ({decision['reason']})")
    if result.status in ("blocked", "waiting_for_approval"):
        print(f"AUTHORIZE=FAIL {result.status}: {result.failure or result.goal.get('details')}")
        return 1
    print("AUTHORIZE=PASS")

    call = result.invocations[-1] if result.invocations else None
    status_code = int(call.get("status_code") or 0) if call else 0
    if call is None or status_code == 0 or status_code in _UNAVAILABLE:
        print(f"HTTP_EXECUTION=BLIND status={status_code} error={result.failure}")
        return EX_TEMPFAIL
    print(f"HTTP_EXECUTION={'PASS' if status_code < 400 else 'FAIL'} method={call['method']} path={call['path']} status={status_code}")
    if "response_valid" in call:
        print(f"RESPONSE_VALIDATION={'PASS' if call['response_valid'] else 'FAIL'} matched={call.get('response_matched')}")
    for ev in result.evidence:
        if ev.kind == "evidence_check":
            for req in ev.claim["requirements"]:
                print(f"EVIDENCE {req['id']} {'PASS' if req['passed'] else 'FAIL'} ({req['assertion']})")

    if result.status != "satisfied":
        print(f"GOAL_EVALUATION=FAIL {result.failure} world_state={json.dumps(result.final_state, sort_keys=True)}")
        return 1
    print("GOAL_EVALUATION=PASS")
    print("PROVEN=YES")
    print(f"CONTRACT={result.contract_ref}")
    print(f"LEDGER_HEAD={result.ledger_head}")
    print(f"WORLD_STATE={json.dumps(result.final_state, sort_keys=True)}")
    if record_dir:
        # The bound IR is what the run executed and what the record's digests name;
        # with it, `gluless verify` needs neither the .glu, the OpenAPI nor the API.
        contract_ir = record_dir / f"{result.run}.contract.json"
        contract_ir.write_text(ir.dump_contract(contract), encoding="utf-8")
        print(f"RECORD={record_dir / (result.run + '.json')}")
        print(f"CONTRACT_IR={contract_ir}")
    return 0


def verify_record(
    contract_path: Path,
    record_path: Path,
    openapi_path: Optional[Path] = None,
    head: Optional[str] = None,
    signer: Optional[str] = None,
) -> int:
    """Re-derive a run's verdict offline from its record and the contract."""
    text = contract_path.read_text(encoding="utf-8")
    if contract_path.suffix == ".glu":
        if openapi_path is None:
            print("PARSE=FAIL a .glu contract needs --openapi (local file) to bind its Utilities; or pass the IR JSON")
            return EX_CONFIG
        contract = _bind_utilities(parse_file(str(contract_path)), openapi_path, offline_only=True)
    else:
        try:
            contract = ir.load_contract(text)
        except ValueError as e:
            print(f"PARSE=FAIL not an IR v0.1 contract: {e.__class__.__name__}")
            return 1
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except ValueError:
        print("RECORD=FAIL not JSON")
        return 1
    report = offline.verify(contract, record if isinstance(record, dict) else {}, head=head, signer=signer)
    for line in report.lines():
        print(line)
    return 0 if report.verified else 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gluless", description="GluLess Goal · Limits · Utilities CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    prove_p = sub.add_parser("prove", help="Parse, authorize, execute, and evaluate a .glu Goal")
    prove_p.add_argument(
        "--contract",
        default=os.environ.get(ENV_CONTRACT, ""),
        help=f"Path to .glu contract (or ${ENV_CONTRACT})",
    )
    prove_p.add_argument(
        "--openapi",
        default=os.environ.get(ENV_OPENAPI, ""),
        help=f"Path or http(s) URL of the OpenAPI document (or ${ENV_OPENAPI})",
    )
    prove_p.add_argument(
        "--base-url",
        default=os.environ.get(ENV_BASE_URL, ""),
        help=f"API base URL including version prefix (or ${ENV_BASE_URL})",
    )
    prove_p.add_argument(
        "--inputs",
        default=os.environ.get(ENV_INPUTS, ""),
        help=f'JSON object of Utility inputs, {{"<utility id>": {{"<param>": value}}}} (or ${ENV_INPUTS})',
    )
    prove_p.add_argument(
        "--record",
        default=os.environ.get(ENV_RECORD, ""),
        help=f"Directory to write the run record and bound contract IR for `gluless verify` (or ${ENV_RECORD})",
    )
    prove_p.add_argument(
        "--mock",
        action="store_true",
        help="Use the ephemeral all-healthy Monitoring demo mock. Never implied: an empty --base-url is a config error",
    )

    verify_p = sub.add_parser("verify", help="Re-check a run record against its contract, offline")
    verify_p.add_argument("--contract", required=True, help="Contract IR JSON (as `prove --record` writes it), or a .glu with --openapi")
    verify_p.add_argument("--record", required=True, help="Run record JSON (RunStore snapshot or Result)")
    verify_p.add_argument("--openapi", default="", help="Local OpenAPI file, only to bind a .glu contract")
    verify_p.add_argument("--signer", default="", help="Require the record to carry an attestation signed by this did:key")
    verify_p.add_argument("--head", default="", help="Ledger head published when the run ended (`prove` prints LEDGER_HEAD). Without it, "
                          "verify cannot detect a record re-sealed end to end; the LEDGER line says unpinned")
    surface_p = sub.add_parser("surface", help="Show statically what a contract could do: every Utility, its authority decision, effects and budgets")
    surface_p.add_argument("--contract", required=True, help="Contract IR JSON, or a .glu with --openapi")
    surface_p.add_argument("--openapi", default="", help="Local OpenAPI file, only to bind a .glu contract")
    surface_p.add_argument("--json", action="store_true", help="Emit the report as JSON instead of lines")
    resolve_p = sub.add_parser("resolve", help="Resolve an IR 0.2 composition document (refs) into an IR 0.1 contract")
    resolve_p.add_argument("--document", required=True, help="Composition JSON with goal://, limit://, utility:// refs")
    resolve_p.add_argument("--refs", default="", help="Content-addressed store directory (<hex>.json); definitions in the document win")
    resolve_p.add_argument("--out", default="", help="Write the resolved IR 0.1 contract JSON here")

    publish_p = sub.add_parser("publish", help="Publish a Goal, Limit, Utility or EvidenceRequirement node into a content-addressed store and print its ref")
    publish_p.add_argument("--kind", required=True, choices=["goal", "limit", "utility", "evidence_requirement"])
    publish_p.add_argument("--name", required=True, help="Human name carried in the ref; the digest binds the content")
    publish_p.add_argument("--node", required=True, help="JSON file holding the node")
    publish_p.add_argument("--refs", required=True, help="Store directory to write <hex>.json into")

    keygen_p = sub.add_parser("keygen", help="Create an Ed25519 runtime identity: writes the 32-byte seed, prints its did:key")
    keygen_p.add_argument("--out", required=True, help="Seed file to create (mode 0600); point GLULESS_SIGNING_KEY_FILE at it. Never commit it")
    diff_p = sub.add_parser("diff", help="Contract Decision Record: what changed in authority between two contracts")
    diff_p.add_argument("--before", required=True, help="Contract IR JSON (or .glu with --openapi)")
    diff_p.add_argument("--after", required=True, help="Contract IR JSON (or .glu with --openapi)")
    diff_p.add_argument("--openapi", default="", help="Local OpenAPI file, only to bind .glu contracts")
    diff_p.add_argument("--json", action="store_true", help="Emit the record as JSON instead of lines")
    diff_p.add_argument("--fail-on-widening", action="store_true", help="Exit 2 when any Utility gains authority (a CI gate)")
    render_p = sub.add_parser("render", help="Project a contract IR to canonical .glu text (text is a projection, the IR is the source)")
    render_p.add_argument("--contract", required=True, help="Contract IR JSON")
    render_p.add_argument("--out", default="", help="Write the .glu here (stdout otherwise)")
    render_p.add_argument("--check", action="store_true", help="Exit 2 unless the text re-parses to the same digest (ROUNDTRIP=EXACT)")
    return parser


def _load_any_contract(contract_path: Path, openapi_path: Optional[Path]):
    """IR JSON, or a .glu bound offline against a local OpenAPI file. Returns (contract, error_line)."""
    if contract_path.suffix == ".glu":
        if openapi_path is None:
            return None, "PARSE=FAIL a .glu contract needs --openapi (local file) to bind its Utilities; or pass the IR JSON"
        return _bind_utilities(parse_file(str(contract_path)), openapi_path, offline_only=True), None
    try:
        return ir.load_contract(contract_path.read_text(encoding="utf-8")), None
    except ValueError as e:
        return None, f"PARSE=FAIL not an IR v0.1 contract: {e.__class__.__name__}"


def diff_report(before_path: Path, after_path: Path, openapi_path: Optional[Path], as_json: bool, fail_on_widening: bool) -> int:
    """Contract Decision Record between two contracts. Exit 0 unchanged or narrowed; 2 when
    --fail-on-widening and authority grew; 1 when either side is invalid."""
    from gluless.diff import diff as _diff

    before, err = _load_any_contract(before_path, openapi_path)
    if err:
        print(err)
        return 1
    after, err = _load_any_contract(after_path, openapi_path)
    if err:
        print(err)
        return 1
    report = _diff(before, after)
    if as_json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        for line in report.lines():
            print(line)
    if not (report.before_valid and report.after_valid):
        return 1
    if fail_on_widening and report.widening:
        return 2
    return 0
def render_glu(contract_path: Path, out: Optional[Path], check: bool) -> int:
    """Project IR to .glu, prove the round trip by digest, and name every loss."""
    from gluless import render as projection

    try:
        contract = ir.load_contract(contract_path.read_text(encoding="utf-8"))
    except ValueError as e:
        print(f"PARSE=FAIL not an IR v0.1 contract: {e.__class__.__name__}")
        return 1
    text, exact, again = projection.roundtrip(contract)
    if out is not None:
        out.write_text(text, encoding="utf-8")
        print(f"WROTE {out}")
    else:
        sys.stdout.write(text)
    print(f"CONTRACT_REF={ir.contract_id_ref(contract)}")
    print(f"PROJECTION_REF={ir.contract_id_ref(again) if again is not None else 'unparseable'}")
    print(f"ROUNDTRIP={'EXACT' if exact else 'PROJECTION'}")
    for loss in projection.losses(contract):
        print(f"LOSS {loss}")
    return 0 if exact or not check else 2


def surface_report(contract_path: Path, openapi_path: Optional[Path] = None, as_json: bool = False) -> int:
    """Render the authority surface of a contract. Offline; exit 0 when the contract is valid."""
    from gluless.surface import surface as _surface

    text = contract_path.read_text(encoding="utf-8")
    if contract_path.suffix == ".glu":
        if openapi_path is None:
            print("PARSE=FAIL a .glu contract needs --openapi (local file) to bind its Utilities; or pass the IR JSON")
            return EX_CONFIG
        contract = _bind_utilities(parse_file(str(contract_path)), openapi_path, offline_only=True)
    else:
        try:
            contract = ir.load_contract(text)
        except ValueError as e:
            print(f"PARSE=FAIL not an IR v0.1 contract: {e.__class__.__name__}")
            return 1
    report = _surface(contract)
    if as_json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        for line in report.lines():
            print(line)
    return 0 if report.valid else 1


def resolve_document(document_path: Path, store: Optional[Path], out: Optional[Path]) -> int:
    from gluless import compose

    try:
        doc = compose.load_composition(document_path.read_text(encoding="utf-8"))
        contract, resolved = compose.resolve(doc, store)
    except compose.ResolutionError as e:
        print(f"RESOLVE=FAIL code={e.code} {e}")
        return 1
    except ValueError as e:
        print(f"RESOLVE=FAIL resolved contract is not valid IR 0.1 ({e.__class__.__name__})")
        return 1
    for r in resolved:
        print(f"RESOLVED {r}")
    print(f"RESOLVE=PASS refs={len(resolved)}")
    print(f"CONTRACT_REF={ir.contract_id_ref(contract)}")
    if out is not None:
        out.write_text(ir.dump_contract(contract) + "\n", encoding="utf-8")
        print(f"WROTE {out}")
    return 0


def publish_node(kind: str, name: str, node_path: Path, store: Path) -> int:
    from gluless import compose

    try:
        node = compose.KINDS[kind].model_validate_json(node_path.read_text(encoding="utf-8"))
    except ValueError as e:
        print(f"PUBLISH=FAIL node is not a valid {kind} ({e.__class__.__name__})")
        return 1
    ref, path = compose.publish(kind, name, node, store)
    print(f"REF={ref}")
    print(f"WROTE {path}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "prove":
        if not args.contract:
            print(f"missing --contract or ${ENV_CONTRACT}", file=sys.stderr)
            return EX_CONFIG
        if not args.openapi:
            print(f"missing --openapi or ${ENV_OPENAPI}", file=sys.stderr)
            return EX_CONFIG
        contract_path = Path(args.contract).expanduser().resolve()
        openapi_path: Any = args.openapi
        if not contract_path.is_file():
            print(f"contract not found: {contract_path}", file=sys.stderr)
            return EX_CONFIG
        if not openapi_path.startswith(("http://", "https://")):
            openapi_path = Path(openapi_path).expanduser().resolve()
            if not openapi_path.is_file():
                print(f"openapi not found: {openapi_path}", file=sys.stderr)
                return EX_CONFIG
        try:
            inputs = json.loads(args.inputs) if args.inputs.strip() else {}
        except ValueError:
            inputs = None
        if not isinstance(inputs, dict) or not all(isinstance(v, dict) for v in inputs.values()):
            print('--inputs must be a JSON object of {"<utility id>": {...}}', file=sys.stderr)
            return EX_CONFIG
        base_url = args.base_url.strip() or None
        if base_url is None and not args.mock:
            # Fail closed: an empty base URL never falls back to the all-healthy mock.
            print(f"missing --base-url or ${ENV_BASE_URL}; pass --mock explicitly for the demo mock", file=sys.stderr)
            return EX_CONFIG
        record_dir = Path(args.record).expanduser().resolve() if args.record.strip() else None
        return prove(contract_path, openapi_path, base_url, use_mock=bool(args.mock), inputs=inputs, record_dir=record_dir)
    if args.command == "verify":
        contract_path = Path(args.contract).expanduser().resolve()
        record_path = Path(args.record).expanduser().resolve()
        for label, path in (("contract", contract_path), ("record", record_path)):
            if not path.is_file():
                print(f"{label} not found: {path}", file=sys.stderr)
                return EX_CONFIG
        openapi = None
        if args.openapi:
            if args.openapi.startswith(("http://", "https://")):
                print("verify is offline: --openapi must be a local file", file=sys.stderr)
                return EX_CONFIG
            openapi = Path(args.openapi).expanduser().resolve()
        return verify_record(contract_path, record_path, openapi, head=args.head.strip() or None, signer=args.signer.strip() or None)
    if args.command == "surface":
        contract_path = Path(args.contract).expanduser().resolve()
        if not contract_path.is_file():
            print(f"contract not found: {contract_path}", file=sys.stderr)
            return EX_CONFIG
        openapi = None
        if args.openapi:
            if args.openapi.startswith(("http://", "https://")):
                print("surface is offline: --openapi must be a local file", file=sys.stderr)
                return EX_CONFIG
            openapi = Path(args.openapi).expanduser().resolve()
        return surface_report(contract_path, openapi, as_json=bool(args.json))
    if args.command == "resolve":
        document_path = Path(args.document).expanduser().resolve()
        if not document_path.is_file():
            print(f"document not found: {document_path}", file=sys.stderr)
            return EX_CONFIG
        store = Path(args.refs).expanduser().resolve() if args.refs.strip() else None
        out = Path(args.out).expanduser().resolve() if args.out.strip() else None
        return resolve_document(document_path, store, out)
    if args.command == "publish":
        node_path = Path(args.node).expanduser().resolve()
        if not node_path.is_file():
            print(f"node not found: {node_path}", file=sys.stderr)
            return EX_CONFIG
        return publish_node(args.kind, args.name, node_path, Path(args.refs).expanduser().resolve())
    if args.command == "keygen":
        from gluless import signing

        out = Path(args.out).expanduser().resolve()
        if out.exists():
            print(f"refusing to overwrite existing key file: {out}", file=sys.stderr)
            return EX_CONFIG
        try:
            signer, seed = signing.Signer.generate()
        except signing.SigningError as e:
            print(str(e), file=sys.stderr)
            return EX_CONFIG
        out.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(out), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(seed)
        print(f"SIGNER={signer.did}")
        print(f"KEY_FILE={out}")
        return 0
    if args.command == "diff":
        before_path = Path(args.before).expanduser().resolve()
        after_path = Path(args.after).expanduser().resolve()
        for p in (before_path, after_path):
            if not p.is_file():
                print(f"contract not found: {p}", file=sys.stderr)
                return EX_CONFIG
        openapi = None
        if args.openapi:
            if args.openapi.startswith(("http://", "https://")):
                print("diff is offline: --openapi must be a local file", file=sys.stderr)
                return EX_CONFIG
            openapi = Path(args.openapi).expanduser().resolve()
        return diff_report(before_path, after_path, openapi, bool(args.json), bool(args.fail_on_widening))
    if args.command == "render":
        contract_path = Path(args.contract).expanduser().resolve()
        if not contract_path.is_file():
            print(f"contract not found: {contract_path}", file=sys.stderr)
            return EX_CONFIG
        return render_glu(contract_path, Path(args.out).expanduser().resolve() if args.out.strip() else None, bool(args.check))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

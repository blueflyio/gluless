"""Gas City Formula v2 check for `gluless-prove`.

Gas City runs a check script with a whitelisted environment (PATH, HOME set to
the city, GC_* convergence vars), so operator env vars never reach it. Formula
vars arrive the native way: as metadata on the iteration bead the check judges
(`GC_BEAD_ID`), read with `bd show <id> --json`. Values are untrusted and only
ever passed as argv, never through a shell.

Outside Gas City (no `GC_BEAD_ID`) the same inputs come from GLULESS_CONTRACT,
GLULESS_OPENAPI, GLULESS_BASE_URL and GLULESS_INPUTS, so CI and operators run the identical
path.

Exit status follows the Formula v2 check contract:
  0   the Goals hold with the required evidence
  75  EX_TEMPFAIL: the bead store or the API could not be reached; no verdict,
      so Gas City re-runs without spending an attempt
  78  EX_CONFIG: the check cannot run as configured (missing contract, OpenAPI or
      base_url); the step stays open and no attempt is spent. The check never
      proves against the built-in mock: a mock verdict is not acceptance evidence
  1   any other "not yet"
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

from gluless import cli

EX_TEMPFAIL = cli.EX_TEMPFAIL
EX_CONFIG = cli.EX_CONFIG
METADATA_KEYS = {
    "contract": "gluless.contract",
    "openapi": "gluless.openapi",
    "base_url": "gluless.base_url",
    "inputs": "gluless.inputs",
}
ENV_KEYS = {
    "contract": cli.ENV_CONTRACT,
    "openapi": cli.ENV_OPENAPI,
    "base_url": cli.ENV_BASE_URL,
    "inputs": cli.ENV_INPUTS,
}


class InfrastructureError(Exception):
    """The check could not reach what it needs in order to give a verdict."""


def bead_inputs(bead_id: str, bd: str = "bd") -> Dict[str, str]:
    """Read the gluless.* metadata of one bead with `bd show <id> --json`."""
    try:
        proc = subprocess.run(  # noqa: S603 (argv list, no shell)
            [bd, "show", bead_id, "--json"], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise InfrastructureError(f"bd show {bead_id}: {e.__class__.__name__}") from e
    if proc.returncode != 0:
        raise InfrastructureError(f"bd show {bead_id} exited {proc.returncode}: {proc.stderr.strip()[:200]}")
    try:
        rows = json.loads(proc.stdout)
        metadata = (rows[0] if isinstance(rows, list) else rows).get("metadata") or {}
    except (ValueError, IndexError, AttributeError) as e:
        raise InfrastructureError(f"bd show {bead_id}: unreadable JSON") from e
    return {name: str(metadata.get(key) or "") for name, key in METADATA_KEYS.items()}


def env_inputs(environ: Dict[str, str]) -> Dict[str, str]:
    return {name: environ.get(key, "") for name, key in ENV_KEYS.items()}


def defaults(pack_root: Path) -> Dict[str, Optional[Path]]:
    """Pack defaults. The OpenAPI default exists only when the pack ships inside
    a GluLess checkout (pack/../api/openapi.yaml)."""
    openapi = pack_root.parent / "api" / "openapi.yaml"
    return {
        "contract": pack_root / "assets" / "contracts" / "services-healthy.glu",
        "openapi": openapi if openapi.is_file() else None,
    }


def prove_argv(inputs: Dict[str, str], pack_root: Path) -> List[str]:
    fallback = defaults(pack_root)
    argv = ["prove"]
    for name in ("contract", "openapi"):
        value = inputs.get(name) or (str(fallback[name]) if fallback[name] else "")
        if not value:
            raise ValueError(f"no {name}: set the formula var '{name}'")
        argv += [f"--{name}", value]
    if inputs.get("inputs", "").strip():
        argv += ["--inputs", inputs["inputs"]]
    base_url = inputs.get("base_url", "").strip()
    if not base_url:
        raise ValueError("no base_url: set the formula var 'base_url'; the check never proves against the mock")
    argv += ["--base-url", base_url]
    return argv


def main(pack_root: Path, environ: Optional[Dict[str, str]] = None) -> int:
    environ = dict(os.environ if environ is None else environ)
    bead_id = environ.get("GC_BEAD_ID", "").strip()
    try:
        inputs = bead_inputs(bead_id) if bead_id else env_inputs(environ)
    except InfrastructureError as e:
        print(f"gluless-check: {e}", file=sys.stderr)
        return EX_TEMPFAIL
    try:
        argv = prove_argv(inputs, pack_root)
    except ValueError as e:
        print(f"gluless-check: {e}", file=sys.stderr)
        return EX_CONFIG
    return cli.main(argv)

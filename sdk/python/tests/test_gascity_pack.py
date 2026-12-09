"""G2 repo side: the gluless pack as Gas City itself loads and runs it.

Runs only with GLULESS_GC_BIN set to a `gc` built at the pinned upstream
commit (.github/workflows/g2-gascity-pack.yml). It compiles `gluless-prove`
through `gc formula show` in the validation city, then runs the check path that
gc resolved, in the environment Gas City's check lane gives it.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CITY = REPO_ROOT / "conformance" / "harness" / "gascity" / "validation-city"
GC = os.environ.get("GLULESS_GC_BIN", "")
#: convergence.SafePATH at the pinned commit; HOME is the city (sandbox).
SAFE_PATH = "/usr/local/bin:/usr/bin:/bin"

pytestmark = pytest.mark.skipif(not GC, reason="GLULESS_GC_BIN not set")


@pytest.fixture(scope="module")
def recipe():
    out = subprocess.run([GC, "formula", "show", "gluless-prove", "--json"], cwd=CITY, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return {step["id"]: step for step in json.loads(out.stdout)["steps"]}


def test_the_pack_formula_compiles_from_the_import(recipe):
    control = recipe["gluless-prove.prove"]["metadata"]
    assert control["gc.kind"] == "ralph"
    assert control["gc.check_mode"] == "exec"
    assert Path(control["gc.check_path"]) == REPO_ROOT / "pack" / "assets" / "scripts" / "checks" / "gluless-check"


def test_formula_vars_reach_the_judged_bead_as_metadata(recipe):
    meta = recipe["gluless-prove.prove.iteration.1"]["metadata"]
    assert meta["gluless.contract"] == "{{contract}}"
    assert meta["gluless.openapi"] == "{{openapi}}"
    assert meta["gluless.base_url"] == "{{base_url}}"


def _sandbox(tmp_path: Path, bead_meta: dict) -> dict:
    """The check lane's whitelisted env, with a `bd` that serves the bead."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    bd = bin_dir / "bd"
    bd.write_text(f"#!{sys.executable}\nimport sys\nsys.stdout.write({json.dumps([{'metadata': bead_meta}])!r})\n")
    bd.chmod(0o755)
    return {"PATH": f"{bin_dir}:{SAFE_PATH}", "HOME": str(CITY), "GC_BEAD_ID": "gluless-prove.prove.iteration.1"}


def _check(recipe, env):
    path = recipe["gluless-prove.prove"]["metadata"]["gc.check_path"]
    return subprocess.run([path], cwd=CITY, env=env, capture_output=True, text=True, timeout=120)


def test_the_resolved_check_proves_in_the_check_sandbox(recipe, tmp_path):
    from gluless import cli

    base_url, server, _ = cli._start_mock()
    try:
        run = _check(recipe, _sandbox(tmp_path, {"gluless.contract": "", "gluless.openapi": "", "gluless.base_url": base_url}))
    finally:
        server.shutdown()
    assert run.returncode == 0, run.stdout + run.stderr
    assert "PROVEN=YES" in run.stdout


def test_an_empty_base_url_is_exit_78_in_the_check_sandbox(recipe, tmp_path):
    run = _check(recipe, _sandbox(tmp_path, {"gluless.contract": "", "gluless.openapi": "", "gluless.base_url": ""}))
    assert run.returncode == 78, run.stdout + run.stderr
    assert "PROVEN=YES" not in run.stdout


def test_an_unreachable_api_is_exit_75_in_the_check_sandbox(recipe, tmp_path):
    run = _check(recipe, _sandbox(tmp_path, {"gluless.base_url": "http://127.0.0.1:9/v0"}))
    assert run.returncode == 75, run.stdout + run.stderr

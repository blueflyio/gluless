"""Generate the canonical IR JSON Schemas from `gluless.models`.

`models.py` is authored; `api/contract.schema.json` and
`api/approval.schema.json` are generated. There is exactly one definition, so
they cannot drift, and `tests/test_ir_schema.py` fails if a checked-in file
stops matching.

    python -m gluless.schema            # print the contract schema to stdout
    python -m gluless.schema --write    # rewrite every generated schema
    python -m gluless.schema --check    # exit non-zero if any is stale
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Type

from pydantic import BaseModel

from gluless.compose import COMPOSITION_SCHEMA_ID, Composition
from gluless.models import APPROVAL_SCHEMA_ID, SCHEMA_ID, Approval, Contract

#: Repo-relative location of the generated schema. Kept next to api/openapi.yaml
#: because it is a language-neutral artifact, not a Python one: the Go and
#: TypeScript SDKs consume this file, not models.py.
SCHEMA_RELPATH = "api/contract.schema.json"
APPROVAL_SCHEMA_RELPATH = "api/approval.schema.json"
COMPOSITION_SCHEMA_RELPATH = "api/composition.schema.json"

#: Every generated artifact: repo-relative path -> (root model, $id).
GENERATED: Dict[str, tuple] = {
    SCHEMA_RELPATH: (Contract, SCHEMA_ID),
    APPROVAL_SCHEMA_RELPATH: (Approval, APPROVAL_SCHEMA_ID),
    COMPOSITION_SCHEMA_RELPATH: (Composition, COMPOSITION_SCHEMA_ID),
}


def _build(model: Type[BaseModel], schema_id: str) -> Dict[str, Any]:
    schema = model.model_json_schema(mode="serialization")
    # Pydantic emits the draft 2020-12 dialect.
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": schema_id,
        **schema,
    }


def build_schema() -> Dict[str, Any]:
    """Return the canonical JSON Schema for a GluLess Contract IR document."""
    return _build(Contract, SCHEMA_ID)


def build_approval_schema() -> Dict[str, Any]:
    """Return the canonical JSON Schema for a GluLess Approval record."""
    return _build(Approval, APPROVAL_SCHEMA_ID)


def _repo_root() -> Path:
    # gluless/schema.py -> gluless -> python -> sdk -> <repo root>
    return Path(__file__).resolve().parents[3]


def schema_path(relpath: str = SCHEMA_RELPATH) -> Path:
    """Absolute path to a checked-in schema, located from this file."""
    return _repo_root() / relpath


def render(relpath: str = SCHEMA_RELPATH) -> str:
    model, schema_id = GENERATED[relpath]
    return json.dumps(_build(model, schema_id), indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gluless.schema", description=__doc__)
    parser.add_argument("--write", action="store_true", help=f"rewrite {SCHEMA_RELPATH}")
    parser.add_argument("--check", action="store_true", help="exit non-zero if the checked-in schema is stale")
    args = parser.parse_args(argv)

    if args.write:
        for relpath in GENERATED:
            target = schema_path(relpath)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(render(relpath), encoding="utf-8")
            print(f"wrote {target}")
        return 0
    if args.check:
        stale = 0
        for relpath in GENERATED:
            target = schema_path(relpath)
            if not target.exists():
                print(f"missing {target}; run: python -m gluless.schema --write", file=sys.stderr)
                stale += 1
            elif target.read_text(encoding="utf-8") != render(relpath):
                print(f"{target} is stale; run: python -m gluless.schema --write", file=sys.stderr)
                stale += 1
            else:
                print(f"{target} is current")
        return 1 if stale else 0

    sys.stdout.write(render())
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    raise SystemExit(main())

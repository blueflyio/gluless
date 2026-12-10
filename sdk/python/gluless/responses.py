"""Response validation against `transport.responses`.

An importer carries each operation's declared responses (status -> JSON
Schema). The runtime enforces them: a response whose status was not declared,
or whose body does not validate against the declared schema, is a failed
invocation. Its body never reaches world state, so a Goal cannot be judged on
data the capability did not promise.

Validation is delegated to `jsonschema` (Draft 2020-12, the dialect of OpenAPI
3.1). The one OpenAPI 3.0 keyword that changes validity, `nullable`, is
translated; every other unknown keyword is ignored as JSON Schema specifies.
An unresolvable `$ref` fails closed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import jsonschema


@dataclass(frozen=True)
class ResponseCheck:
    valid: bool
    status: int
    matched: Optional[str]  # the responses key that applied: "200", "2XX", "default", or None
    errors: List[str] = field(default_factory=list)
    # True only when a declared content schema was applied to the body. A status
    # declared with no schema is a valid response but evidence of nothing.
    schema_checked: bool = False


def select(responses: Dict[str, Any], status: int) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Return (key, schema) for a status: exact code, then range (2XX), then default."""
    keys = {str(k).upper(): k for k in responses}
    for candidate in (str(status), f"{status // 100}XX", "DEFAULT"):
        if candidate in keys:
            key = keys[candidate]
            return str(key), responses[key]
    return None, None


def _nullable(schema: Any) -> Any:
    if isinstance(schema, list):
        return [_nullable(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: _nullable(v) for k, v in schema.items() if k != "nullable"}
    if schema.get("nullable") is True:
        t = out.get("type")
        if isinstance(t, str):
            out["type"] = [t, "null"]
        elif isinstance(t, list) and "null" not in t:
            out["type"] = [*t, "null"]
        elif t is None:
            out = {"anyOf": [out, {"type": "null"}]}
    return out


def check(responses: Dict[str, Any], status: int, body: Any) -> ResponseCheck:
    if not responses:
        return ResponseCheck(False, status, None, ["no responses declared for this utility"])
    key, schema = select(responses, status)
    if key is None:
        return ResponseCheck(False, status, None, [f"status {status} is not a declared response"])
    if schema is None:
        # Declared with no content schema: nothing further is promised.
        return ResponseCheck(True, status, key)
    try:
        validator = jsonschema.Draft202012Validator(_nullable(schema))
        errors = [
            f"{'/'.join(str(p) for p in e.absolute_path) or '<body>'}: {e.message}"
            for e in sorted(validator.iter_errors(body), key=lambda e: list(e.absolute_path))
        ]
    except Exception as e:  # noqa: BLE001 - schema and $ref errors surface lazily; fail closed
        return ResponseCheck(False, status, key, [f"declared schema is not usable: {e.__class__.__name__}"])
    return ResponseCheck(not errors, status, key, errors[:10], schema_checked=True)

"""Response validation against transport.responses (plan Phase 1, first row)."""

import json
from pathlib import Path

import jsonschema
import pytest
from test_gascity_roundtrip import GASCITY_OVERRIDES

from gluless import responses
from gluless.importers.openapi import OpenAPIImporter

ITEM = {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}}


def test_exact_status_wins_over_range_and_default():
    declared = {"200": ITEM, "2XX": {"type": "string"}, "default": {"type": "number"}}
    assert responses.select(declared, 200) == ("200", ITEM)
    assert responses.select(declared, 201)[0] == "2XX"
    assert responses.select(declared, 500)[0] == "default"


def test_range_key_is_case_insensitive():
    assert responses.select({"2xx": ITEM}, 204)[0] == "2xx"


def test_conformant_body_is_valid():
    c = responses.check({"200": ITEM}, 200, {"name": "x"})
    assert c.valid and c.matched == "200" and c.errors == []


def test_nonconformant_body_fails_with_the_path():
    c = responses.check({"200": ITEM}, 200, {"name": 7})
    assert not c.valid
    assert c.errors and c.errors[0].startswith("name:")


def test_undeclared_status_fails_closed():
    c = responses.check({"200": ITEM}, 202, {"name": "x"})
    assert not c.valid and "not a declared response" in c.errors[0]


def test_no_declared_responses_fails_closed():
    assert not responses.check({}, 200, {}).valid


def test_declared_without_content_accepts_any_body():
    assert responses.check({"202": None}, 202, None).valid


@pytest.mark.parametrize("body,ok", [(None, True), ("x", True), (3, False)])
def test_openapi_30_nullable_is_honoured(body, ok):
    assert responses.check({"200": {"type": "string", "nullable": True}}, 200, body).valid is ok


def test_unresolvable_ref_fails_closed():
    c = responses.check({"200": {"$ref": "#/components/schemas/Gone"}}, 200, {})
    assert not c.valid and "not usable" in c.errors[0]


def test_gascity_subset_response_schemas_are_usable():
    """Every declared 2xx schema in the pinned Gas City subset must compile, or
    real responses would fail closed for the wrong reason."""
    text = (Path(__file__).with_name("fixtures") / "gascity-openapi.subset.json").read_text(encoding="utf-8")
    utilities = OpenAPIImporter(name_overrides=GASCITY_OVERRIDES).import_spec(text)
    for u in utilities:
        for key, schema in u.transport.responses.items():
            if key.startswith("2") and schema is not None:
                jsonschema.Draft202012Validator.check_schema(schema)
                assert "$ref" not in json.dumps(schema), f"{u.id} {key} keeps an unresolved $ref"


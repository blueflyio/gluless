"""A2A Agent Card -> Utilities, under the same Limits as OpenAPI and MCP."""

import json
from pathlib import Path

import pytest

from gluless.bindings import UtilityResolver
from gluless.importers.a2a import A2AImporter
from gluless.importers.openapi import UtilityImportError
from gluless.models import SideEffectType, UtilityType

FIXTURE = Path(__file__).parent / "fixtures" / "a2a" / "release-agent.json"


def skills(**kwargs):
    return {u.id: u for u in A2AImporter(**kwargs).import_card(FIXTURE.read_text())}


def test_identity_is_namespace_skills_action():
    got = skills()
    assert sorted(got) == ["ReleaseAgent.skills.cut_release", "ReleaseAgent.skills.release_status", "ReleaseAgent.skills.summarize"]
    cut = got["ReleaseAgent.skills.cut_release"]
    assert (cut.transport.type, cut.transport.method, cut.transport.path) == ("a2a", "message/send", "cut-release")
    assert cut.transport.servers == ["https://agents.example/a2a/release"]
    assert cut.version == "2.1.0"
    assert cut.provenance["protocol_version"] == "0.3.0"


def test_undeclared_skills_are_unknown_mutations():
    summarize = skills()["ReleaseAgent.skills.summarize"]
    assert (summarize.type, summarize.side_effects, summarize.cost) == (UtilityType.MUTATION, SideEffectType.UNKNOWN, None)
    assert summarize.provenance["side_effects_source"] == "undeclared"


def test_the_gluless_extension_declares_effects_and_cost():
    got = skills()
    status = got["ReleaseAgent.skills.release_status"]
    assert (status.type, status.side_effects, status.cost) == (UtilityType.READ, SideEffectType.READ, 1)
    cut = got["ReleaseAgent.skills.cut_release"]
    assert (cut.type, cut.side_effects, cut.cost) == (UtilityType.MUTATION, SideEffectType.INFRASTRUCTURE, 5)


def test_skill_security_overrides_card_security():
    got = skills()
    assert got["ReleaseAgent.skills.cut_release"].auth == [{"bearer": ["release:write"]}]
    assert got["ReleaseAgent.skills.summarize"].auth == [{"bearer": []}]


def test_namespace_and_overrides():
    got = skills(namespace="Release", name_overrides={"cut-release": "Release.release.cut"})
    assert "Release.release.cut" in got and "Release.skills.summarize" in got


@pytest.mark.parametrize(
    "doc, message",
    [
        (json.dumps({"name": "A"}), "skills"),
        (json.dumps({"skills": [{"name": "no id"}]}), "without an id"),
        (json.dumps({"skills": [{"id": "1st"}]}), "selector-safe"),
        (json.dumps({"skills": [{"id": "a-b"}, {"id": "a_b"}]}), "Duplicate utility id"),
        (
            json.dumps({"skills": [{"id": "x"}], "capabilities": {"extensions": [{"uri": "https://gluless.dev/a2a/utility/v0.1", "params": {"skills": {"x": {"side_effects": "maybe"}}}}]}}),
            "side_effects",
        ),
        (
            json.dumps({"skills": [{"id": "x"}], "capabilities": {"extensions": [{"uri": "https://gluless.dev/a2a/utility/v0.1", "params": {"skills": {"x": {"cost": 1.5}}}}]}}),
            "cost",
        ),
        (
            json.dumps({"skills": [], "capabilities": {"extensions": [{"uri": "https://gluless.dev/a2a/utility/v0.1", "params": {}}]}}),
            "params.skills",
        ),
    ],
)
def test_fails_closed(doc, message):
    with pytest.raises(UtilityImportError, match=message):
        A2AImporter().import_card(doc)


def test_the_http_resolver_refuses_an_a2a_utility():
    with pytest.raises(ValueError, match="transport 'a2a'"):
        UtilityResolver().resolve(skills()["ReleaseAgent.skills.release_status"])

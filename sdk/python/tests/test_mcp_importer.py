"""MCP tools/list -> Utilities, under the same Limits as OpenAPI."""

import json
from pathlib import Path

import pytest

from gluless.bindings import UtilityResolver
from gluless.importers.mcp import MCPImporter
from gluless.importers.openapi import UtilityImportError
from gluless.limits import EFFECT_ALLOW, EFFECT_DENY, LimitEvaluator
from gluless.models import Contract, Goal, Limit, SideEffectType, UtilityType

FIXTURE = Path(__file__).parent / "fixtures" / "mcp" / "github-tools.json"
SERVER = {"name": "github-mcp", "version": "1.4.0"}


def tools(**kwargs):
    return {u.id: u for u in MCPImporter(**kwargs).import_tools(FIXTURE.read_text(), server_info=SERVER)}


def test_identity_is_namespace_tools_action():
    got = tools()
    assert sorted(got) == [
        "githubmcp.tools.add_issue_comment",
        "githubmcp.tools.delete_branch",
        "githubmcp.tools.get_issue",
        "githubmcp.tools.issues.close",
    ]
    comment = got["githubmcp.tools.add_issue_comment"]
    assert comment.transport.type == "mcp"
    assert comment.transport.method == "tools/call"
    assert comment.transport.path == "add-issue-comment"  # the exact name the server is called with
    assert comment.provenance["source_type"] == "mcp"
    assert comment.version == "1.4.0"


def test_untrusted_annotations_import_every_tool_as_unknown_mutation():
    got = tools()
    for uid in ("githubmcp.tools.get_issue", "githubmcp.tools.add_issue_comment", "githubmcp.tools.delete_branch"):
        assert got[uid].type == UtilityType.MUTATION
        assert got[uid].side_effects == SideEffectType.UNKNOWN
        assert got[uid].provenance["annotations_trusted"] == "false"


def test_trusted_annotations_map_to_declared_effects():
    got = tools(trust_annotations=True)
    assert (got["githubmcp.tools.get_issue"].type, got["githubmcp.tools.get_issue"].side_effects) == (
        UtilityType.READ,
        SideEffectType.READ,
    )
    assert got["githubmcp.tools.add_issue_comment"].side_effects == SideEffectType.CREATE
    assert got["githubmcp.tools.delete_branch"].side_effects == SideEffectType.UNKNOWN


def test_gluless_meta_declares_side_effects_and_cost():
    close = tools()["githubmcp.tools.issues.close"]
    assert (close.type, close.side_effects, close.cost) == (UtilityType.MUTATION, SideEffectType.UPDATE, 2)


def test_schemas_travel_with_the_utility():
    issue = tools()["githubmcp.tools.get_issue"]
    assert issue.transport.request_body["required"] == ["owner", "repo", "number"]
    assert issue.transport.responses == {"default": {"type": "object", "properties": {"state": {"type": "string"}}, "required": ["state"]}}
    assert tools()["githubmcp.tools.delete_branch"].transport.responses == {"default": None}


def test_namespace_argument_and_overrides():
    got = tools(namespace="GitHub", name_overrides={"delete_branch": "GitHub.branch.delete"})
    assert "GitHub.branch.delete" in got
    assert got["GitHub.branch.delete"].provenance["identity_source"] == "override"
    assert "GitHub.tools.get_issue" in got


@pytest.mark.parametrize(
    "doc, message",
    [
        ({"tools": [{"name": "9lives"}]}, "selector-safe"),
        ({"tools": [{"name": "a b"}]}, "selector-safe"),
        ({"tools": [{"name": "a-b"}, {"name": "a_b"}]}, "Duplicate utility id"),
        ({"tools": [{"description": "x"}]}, "without a name"),
        ({"tools": [], "nextCursor": "p2"}, "paginated"),
        ({"items": []}, "tools"),
        ({"tools": [{"name": "x", "_meta": {"dev.gluless/cost": -1}}]}, "cost"),
        ({"tools": [{"name": "x", "_meta": {"dev.gluless/side-effects": "maybe"}}]}, "side-effects"),
    ],
)
def test_fails_closed(doc, message):
    with pytest.raises(UtilityImportError, match=message):
        MCPImporter().import_tools(json.dumps(doc))


def test_one_limit_set_governs_mcp_tools():
    got = tools(namespace="GitHub", trust_annotations=True)
    contract = Contract(
        id="c",
        goals=[Goal(id="g", expression="state == closed")],
        limits=[
            Limit(id="l0", action_pattern="deny *"),
            Limit(id="l1", action_pattern="allow read"),
            Limit(id="l2", action_pattern="allow GitHub.tools.issues.*"),
        ],
        utilities=list(got.values()),
    )
    ev = LimitEvaluator(contract)
    assert ev.evaluate(got["GitHub.tools.get_issue"]).effect == EFFECT_ALLOW
    assert ev.evaluate(got["GitHub.tools.issues.close"]).effect == EFFECT_ALLOW
    assert ev.evaluate(got["GitHub.tools.delete_branch"]).effect == EFFECT_DENY
    assert ev.evaluate(got["GitHub.tools.add_issue_comment"]).effect == EFFECT_DENY


def test_no_default_allow_for_an_untrusted_read():
    got = tools()
    contract = Contract(id="c", goals=[], limits=[], utilities=list(got.values()))
    assert LimitEvaluator(contract).evaluate(got["githubmcp.tools.get_issue"]).effect == EFFECT_DENY


def test_an_mcp_tool_without_a_declared_server_is_refused_before_any_io():
    with pytest.raises(ValueError, match="No MCP server declared"):
        UtilityResolver("http://127.0.0.1:9").resolve(tools()["githubmcp.tools.get_issue"])


def test_an_mcp_tool_is_called_only_on_its_own_server_with_its_own_headers():
    got = {
        u.id: u
        for u in MCPImporter().import_tools(
            FIXTURE.read_text(), server_info=SERVER, server_url="https://mcp.example/mcp"
        )
    }
    binding = UtilityResolver(
        "http://127.0.0.1:9",
        headers={"Authorization": "Bearer http-api"},
        server_headers={"https://mcp.example/mcp": {"Authorization": "Bearer mcp"}},
    ).resolve(got["githubmcp.tools.get_issue"])
    assert binding.server == "https://mcp.example/mcp"  # the run's HTTP server_url never redirects it
    assert binding.tool == "get_issue"
    assert binding.headers == {"Authorization": "Bearer mcp"}  # never the HTTP API's token

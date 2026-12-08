"""G3: OpenAPI, MCP and A2A Utilities in one contract under one Limit set.

Each source goes through its real importer. One LimitEvaluator, one budget
account and one validator govern the result; the source family changes nothing.
"""

from pathlib import Path

from gluless import validate
from gluless.importers.a2a import A2AImporter
from gluless.importers.mcp import MCPImporter
from gluless.importers.openapi import OpenAPIImporter
from gluless.limits import EFFECT_ALLOW, EFFECT_APPROVAL, EFFECT_DENY, LimitEvaluator
from gluless.models import Contract, Goal, Limit

HERE = Path(__file__).parent
REPO = HERE.parents[2]


def utilities():
    openapi = OpenAPIImporter().import_spec((REPO / "api" / "openapi.yaml").read_text())
    mcp = MCPImporter(namespace="GitHub", trust_annotations=True).import_tools(
        (HERE / "fixtures" / "mcp" / "github-tools.json").read_text()
    )
    a2a = A2AImporter(namespace="Release").import_card((HERE / "fixtures" / "a2a" / "release-agent.json").read_text())
    return {u.id: u for u in [*openapi, *mcp, *a2a]}


def contract(limits):
    return Contract(
        id="g3",
        goals=[Goal(id="g", expression="services.healthy == true")],
        limits=[Limit(id=f"l{i}", action_pattern=rule) for i, rule in enumerate(limits)],
        utilities=list(utilities().values()),
    )


LIMITS = [
    "deny *",
    "allow read",
    "require approval for infrastructure",
    "allow GitHub.tools.issues.*",
    "budget calls 10",
]


def test_the_contract_is_valid_across_three_sources():
    c = contract(LIMITS)
    assert {u.transport.type for u in c.utilities} == {"openapi", "mcp", "a2a"}
    assert validate.validate(c) == []


def test_one_limit_set_decides_every_source_the_same_way():
    c = contract(LIMITS)
    ev = LimitEvaluator(c)
    decision = {u.id: ev.evaluate(u).effect for u in c.utilities}
    # read is a category: it allows a read from every family alike
    assert decision["Monitoring.services.list"] == EFFECT_ALLOW
    assert decision["GitHub.tools.get_issue"] == EFFECT_ALLOW
    assert decision["Release.skills.release_status"] == EFFECT_ALLOW
    # an effect class reaches across families
    assert decision["Release.skills.cut_release"] == EFFECT_APPROVAL
    # a prefix selector reaches one family's namespace
    assert decision["GitHub.tools.issues.close"] == EFFECT_ALLOW
    # everything else stays denied, whatever its source
    assert decision["GitHub.tools.delete_branch"] == EFFECT_DENY
    assert decision["Release.skills.summarize"] == EFFECT_DENY


def test_a_selector_naming_no_utility_is_refused_whatever_the_source():
    codes = {v.code for v in validate.validate(contract(["deny *", "allow Release.skills.deploy"]))}
    assert "limit.selector_unmatched" in codes

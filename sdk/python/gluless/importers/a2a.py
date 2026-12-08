"""A2A Agent Card -> Utility importer.

Input is what an A2A agent itself publishes: its Agent Card
(`/.well-known/agent-card.json`). Each skill becomes one Utility under the same
IR, Limits and budgets as an OpenAPI operation or an MCP tool.

Identity (deterministic, collision-free or fail closed):

    namespace  = namespace argument | slug(card.name) | default_namespace
    resource   = "skills"
    action     = the skill id; '-' becomes '_', '.' separates segments
    id         = f"{namespace}.skills.{action}"

`name_overrides` maps a skill id to "<Ns>.<resource>.<action>" for cards you do
not own, as for the other importers.

Side effects. An Agent Card says nothing about what a skill changes, so every
skill imports as a MUTATION with side effect UNKNOWN, denied unless a Limit
names it. An agent's author may declare more through A2A's own extension
mechanism, an entry in `capabilities.extensions`:

    {"uri": "https://gluless.dev/a2a/utility/v0.1",
     "params": {"skills": {"<skill id>": {"side_effects": "read", "cost": 1}}}}

Transport: type "a2a", method "message/send" (v0.3) or "SendMessage" (v1.0),
path = the skill id, servers = [card.url] for v0.3, else the first JSONRPC entry
of `supportedInterfaces`. Auth is the skill's `security`, else the card's.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional

from gluless.importers.mcp import tool_action
from gluless.importers.openapi import UtilityImportError
from gluless.models import SideEffectType, Utility, UtilityTransport, UtilityType

EXTENSION_URI = "https://gluless.dev/a2a/utility/v0.1"
_SEGMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", value)


def _declarations(card: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    caps = card.get("capabilities") if isinstance(card.get("capabilities"), dict) else {}
    for ext in caps.get("extensions") or []:
        if isinstance(ext, dict) and ext.get("uri") == EXTENSION_URI:
            skills = (ext.get("params") or {}).get("skills")
            if not isinstance(skills, dict):
                raise UtilityImportError(f"{EXTENSION_URI}: params.skills must be an object")
            return skills
    return {}


def _endpoint(card: Dict[str, Any]) -> "tuple[List[str], str]":
    """The JSON-RPC endpoint and protocol version a card declares.

    v0.3 cards name `url` and a top-level `protocolVersion`. v1.0 cards list
    `supportedInterfaces`; the first JSONRPC interface is the endpoint.
    """
    if isinstance(card.get("url"), str) and card["url"]:
        return [card["url"]], str(card.get("protocolVersion", ""))
    for iface in card.get("supportedInterfaces") or []:
        if isinstance(iface, dict) and iface.get("protocolBinding") == "JSONRPC" and isinstance(iface.get("url"), str):
            return [iface["url"]], str(iface.get("protocolVersion", ""))
    return [], str(card.get("protocolVersion", ""))


class A2AImporter:
    def __init__(
        self,
        default_namespace: str = "Default",
        namespace: Optional[str] = None,
        name_overrides: Optional[Dict[str, str]] = None,
    ):
        self.default_namespace = default_namespace
        self.namespace = namespace
        self.name_overrides = dict(name_overrides or {})

    def import_card(self, card: Any, source_uri: Optional[str] = None) -> List[Utility]:
        """card: a parsed or JSON-encoded Agent Card."""
        raw = card if isinstance(card, str) else json.dumps(card, sort_keys=True)
        doc = json.loads(card) if isinstance(card, str) else card
        if not isinstance(doc, dict) or not isinstance(doc.get("skills"), list):
            raise UtilityImportError("Invalid A2A Agent Card: expected an object with a 'skills' array")
        namespace = self.namespace or (_slug(str(doc["name"])) if doc.get("name") else self.default_namespace)
        version = str(doc.get("version", "0.0.0"))
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        declared = _declarations(doc)
        card_security = doc.get("security") if isinstance(doc.get("security"), list) else []
        servers, protocol_version = _endpoint(doc)
        method = "message/send" if protocol_version.startswith("0.") else "SendMessage"

        utilities: List[Utility] = []
        seen: Dict[str, str] = {}
        for skill in doc["skills"]:
            if not isinstance(skill, dict) or not isinstance(skill.get("id"), str) or not skill["id"]:
                raise UtilityImportError("A2A skill without an id")
            skill_id = skill["id"]
            where = f"message/send {skill_id}"
            if skill_id in self.name_overrides:
                parts = self.name_overrides[skill_id].split(".")
                if len(parts) < 3 or not all(_SEGMENT.match(p) for p in parts):
                    raise UtilityImportError(f"{where}: override '{self.name_overrides[skill_id]}' is not <Ns>.<resource>.<action>")
                ns, resource, action = parts[0], parts[1], ".".join(parts[2:])
                identity_source = "override"
            else:
                try:
                    ns, resource, action = namespace, "skills", tool_action(skill_id)
                except UtilityImportError as e:
                    raise UtilityImportError(f"A2A skill '{skill_id}' has no selector-safe identity; pass a name override") from e
                identity_source = "derived"
            utility_id = f"{ns}.{resource}.{action}"
            if utility_id in seen:
                raise UtilityImportError(
                    f"Duplicate utility id '{utility_id}' for {where} (already used by {seen[utility_id]}); "
                    "pass a name override for one of them"
                )
            seen[utility_id] = where

            decl = declared.get(skill_id) or {}
            utility_type, side_effects = UtilityType.MUTATION, SideEffectType.UNKNOWN
            if "side_effects" in decl:
                try:
                    side_effects = SideEffectType(str(decl["side_effects"]).lower())
                except ValueError as e:
                    raise UtilityImportError(f"{where}: invalid side_effects '{decl['side_effects']}'") from e
                if side_effects in (SideEffectType.NONE, SideEffectType.READ):
                    utility_type = UtilityType.READ
            cost = decl.get("cost")
            if cost is not None and (isinstance(cost, bool) or not isinstance(cost, int) or cost < 0):
                raise UtilityImportError(f"{where}: cost must be a non-negative integer")
            security = skill.get("security") if isinstance(skill.get("security"), list) else card_security

            utilities.append(
                Utility(
                    id=utility_id,
                    name=f"{resource}.{action}",
                    namespace=ns,
                    description=str(skill.get("description") or skill.get("name") or ""),
                    type=utility_type,
                    side_effects=side_effects,
                    cost=cost,
                    transport=UtilityTransport(
                        type="a2a",
                        method=method,
                        path=skill_id,
                        responses={"default": None},
                        servers=servers,
                    ),
                    auth=security,
                    version=version,
                    provenance={
                        "source_type": "a2a",
                        "source_uri": source_uri or "",
                        "source_version": version,
                        "source_digest": digest,
                        "operation_id": skill_id,
                        "location": where,
                        "identity_source": identity_source,
                        "protocol_version": protocol_version,
                        "side_effects_source": "extension" if "side_effects" in decl else "undeclared",
                    },
                )
            )
        return utilities

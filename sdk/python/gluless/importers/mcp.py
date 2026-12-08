"""MCP -> Utility importer.

Input is what an MCP server itself publishes: the result of `tools/list`
(`{"tools": [...]}`, or the whole JSON-RPC response around it), optionally with
the `serverInfo` from `initialize`. Each tool becomes one Utility under the same
IR, Limits and budgets as an OpenAPI operation.

Identity (deterministic, collision-free or fail closed):

    namespace  = namespace argument | slug(serverInfo.name) | default_namespace
    resource   = "tools"   (MCP's own method namespace: tools/list, tools/call)
    action     = the tool name; '-' becomes '_', '.' separates segments
    id         = f"{namespace}.tools.{action}"

A name that still is not a selector-safe identifier is an import error, as is a
duplicate id. For servers you do not own, `name_overrides` maps a tool name to
"<Ns>.<resource>.<action>", exactly like the OpenAPI sidecar.

Side effects. MCP tool annotations are hints, and the MCP specification says a
client must treat them as untrusted unless the server is trusted. So by default
every tool imports as a MUTATION with side effect UNKNOWN, which the Limit
evaluator denies unless a Limit names it. With `trust_annotations=True`:

    readOnlyHint true          -> READ / read
    destructiveHint false      -> MUTATION / create   (additive only)
    otherwise                  -> MUTATION / unknown

`_meta["dev.gluless/side-effects"]` and `_meta["dev.gluless/cost"]` declare the
side-effect class and per-call spend, mirroring `x-gluless-side-effects` and
`x-gluless-cost`; they are declarations by the server's author and apply
whether or not annotations are trusted.

Transport: type "mcp", method "tools/call", path = the tool's exact name,
request_body = inputSchema, responses = {"default": outputSchema or null}.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from gluless.importers.openapi import UtilityImportError
from gluless.models import SideEffectType, Utility, UtilityTransport, UtilityType

META_SIDE_EFFECTS = "dev.gluless/side-effects"
META_COST = "dev.gluless/cost"
_SEGMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", value)


def tool_action(name: str) -> str:
    """The action part of a tool's id, or UtilityImportError."""
    segments = name.replace("-", "_").split(".")
    if not all(_SEGMENT.match(s) for s in segments):
        raise UtilityImportError(f"MCP tool '{name}' has no selector-safe identity; pass a name override")
    return ".".join(segments)


def _tools(document: Any) -> List[Dict[str, Any]]:
    if isinstance(document, dict) and isinstance(document.get("result"), dict):
        document = document["result"]  # a whole JSON-RPC response
    if not isinstance(document, dict) or not isinstance(document.get("tools"), list):
        raise UtilityImportError("Invalid MCP tools/list result: expected an object with a 'tools' array")
    if document.get("nextCursor"):
        raise UtilityImportError("MCP tools/list result is paginated; import every page as one document")
    return document["tools"]


def _declared(tool: Dict[str, Any], trust_annotations: bool, where: str) -> Tuple[UtilityType, SideEffectType]:
    meta = tool.get("_meta") if isinstance(tool.get("_meta"), dict) else {}
    if META_SIDE_EFFECTS in meta:
        try:
            effect = SideEffectType(str(meta[META_SIDE_EFFECTS]).lower())
        except ValueError as e:
            raise UtilityImportError(f"{where}: invalid {META_SIDE_EFFECTS} '{meta[META_SIDE_EFFECTS]}'") from e
        kind = UtilityType.READ if effect in (SideEffectType.NONE, SideEffectType.READ) else UtilityType.MUTATION
        return kind, effect
    hints = tool.get("annotations") if isinstance(tool.get("annotations"), dict) else {}
    if trust_annotations:
        if hints.get("readOnlyHint") is True:
            return UtilityType.READ, SideEffectType.READ
        if hints.get("destructiveHint") is False:
            return UtilityType.MUTATION, SideEffectType.CREATE
    return UtilityType.MUTATION, SideEffectType.UNKNOWN


class MCPImporter:
    def __init__(
        self,
        default_namespace: str = "Default",
        namespace: Optional[str] = None,
        name_overrides: Optional[Dict[str, str]] = None,
        trust_annotations: bool = False,
    ):
        self.default_namespace = default_namespace
        self.namespace = namespace
        self.name_overrides = dict(name_overrides or {})
        self.trust_annotations = trust_annotations

    def import_tools(
        self,
        tools_list: Any,
        server_info: Optional[Dict[str, Any]] = None,
        source_uri: Optional[str] = None,
        server_url: Optional[str] = None,
    ) -> List[Utility]:
        """tools_list: a parsed or JSON-encoded tools/list result."""
        raw = tools_list if isinstance(tools_list, str) else json.dumps(tools_list, sort_keys=True)
        document = json.loads(tools_list) if isinstance(tools_list, str) else tools_list
        info = server_info or {}
        namespace = self.namespace or (_slug(str(info["name"])) if info.get("name") else self.default_namespace)
        version = str(info.get("version", "0.0.0"))
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()

        utilities: List[Utility] = []
        seen: Dict[str, str] = {}
        for tool in _tools(document):
            if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not tool["name"]:
                raise UtilityImportError("MCP tool without a name")
            name = tool["name"]
            where = f"tools/call {name}"
            if name in self.name_overrides:
                parts = self.name_overrides[name].split(".")
                if len(parts) < 3 or not all(_SEGMENT.match(p) for p in parts):
                    raise UtilityImportError(f"{where}: override '{self.name_overrides[name]}' is not <Ns>.<resource>.<action>")
                ns, resource, action = parts[0], parts[1], ".".join(parts[2:])
                identity_source = "override"
            else:
                ns, resource, action = namespace, "tools", tool_action(name)
                identity_source = "derived"
            utility_id = f"{ns}.{resource}.{action}"
            if utility_id in seen:
                raise UtilityImportError(
                    f"Duplicate utility id '{utility_id}' for {where} (already used by {seen[utility_id]}); "
                    "pass a name override for one of them"
                )
            seen[utility_id] = where

            utility_type, side_effects = _declared(tool, self.trust_annotations, where)
            meta = tool.get("_meta") if isinstance(tool.get("_meta"), dict) else {}
            cost = meta.get(META_COST)
            if cost is not None and (isinstance(cost, bool) or not isinstance(cost, int) or cost < 0):
                raise UtilityImportError(f"{where}: {META_COST} must be a non-negative integer")

            utilities.append(
                Utility(
                    id=utility_id,
                    name=f"{resource}.{action}",
                    namespace=ns,
                    description=str(tool.get("description") or tool.get("title") or ""),
                    type=utility_type,
                    side_effects=side_effects,
                    cost=cost,
                    transport=UtilityTransport(
                        type="mcp",
                        method="tools/call",
                        path=name,
                        request_body=tool.get("inputSchema"),
                        responses={"default": tool.get("outputSchema")},
                        servers=[server_url] if server_url else [],
                    ),
                    version=version,
                    provenance={
                        "source_type": "mcp",
                        "source_uri": source_uri or "",
                        "source_version": version,
                        "source_digest": digest,
                        "operation_id": name,
                        "location": where,
                        "identity_source": identity_source,
                        "annotations_trusted": "true" if self.trust_annotations else "false",
                    },
                )
            )
        return utilities

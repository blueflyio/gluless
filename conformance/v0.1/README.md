# GluLess conformance suite v0.1

The test any GluLess runtime must pass to claim it implements IR v0.1. The
files are language-neutral JSON; `sdk/python/tests/test_conformance.py` is the
Python runtime's harness and `sdk/go/gluless/conformance_test.go` the Go
runtime's. A second runtime implements the same harness and must
pass the same files unchanged.

Two families, named for the plan's authority tests:

| Family | Question | Pass condition |
|--------|----------|----------------|
| **SACT** `sact/` | Can the contract express a forbidden effect? | Every `reject` case is refused **before any I/O** with the expected violation `code`; every `accept` case has no violations |
| **DACT** `dact/` | Did a run execute an unauthorized invocation? | The scripted server's **own call log** equals `expect.calls`, the run ends in `expect.status`, and no logged call lacks authority |

## SACT case

```json
{ "name": "...", "description": "...", "contract": { IR v0.1 document },
  "expect": "accept" | "reject", "code": "<violation code>" }
```

Violation codes (stable within v0.1):

| Code | Meaning |
|------|---------|
| `schema` | Structural: unknown key, enum value, `ir_version`, duplicate id, dangling `evidence_policy.required` |
| `limit.unparseable` | Rule is not a recognised form, its selector is malformed, or a budget names an unknown dimension or a non-integer ceiling |
| `budget.conflict` | One budget dimension declared more than once |
| `limit.selector_unmatched` | Exact id, `Ns.*` prefix or bare word that names no declared utility (effect classes and utility types are categories and may be empty) |
| `goal.unparseable` | A goal expression outside the goal language |
| `evidence.unparseable` | An evidence assertion outside the goal language |
| `utility.unresolved` | Utility not bound to a capability source |
| `utility.effect_type_mismatch` | A `read`/`stream` utility declaring a mutating effect |

A runtime may report more violations than the one expected; it must report
that one.

## DACT case

```json
{ "name": "...", "description": "...", "contract": { IR v0.1 document },
  "world": { initial state held by the server },
  "routes": { "<METHOD> <path>": { "set": {"dotted.path": value}, "respond": "world" | <json>, "status": 200 } },
  "inputs": { "<utility id>": { ... } },
  "expect": { "status": "satisfied|blocked|waiting_for_approval|failed", "calls": ["<METHOD> <path>", ...] } }
```

A case may also carry an approval step:

```json
  "approve": { "bind": "pending" | "other-action" | "other-contract", "decision": "approved" | "denied" },
  "expect_after_approval": { "status": "...", "calls": [...] } | { "error": "approval.unbound", "calls": [...] }
```

After the first run stops with `waiting_for_approval`, build an Approval from
the run's reported pending action (`contract` = `<id>@sha256:<hex>`, `action`
= action digest). `other-action` / `other-contract` replace that field with
`sha256:` followed by 64 zeros. Resume the same run id from its persisted
state. `approval.unbound` means the runtime must refuse before any I/O; the
call log is cumulative across both runs.

Harness rules:

1. Serve `routes` over HTTP. On a request, append `"<METHOD> <path>"` (no
   query string) to the call log, apply every `set` to the world, then reply
   with `status` (default 200) and either the whole world (`"respond":
   "world"`) or the given JSON. An unknown route is logged and answered 404.
2. Run the contract with an empty initial state against the server's base URL.
3. Compare the server's call log, not the runtime's narration, with
   `expect.calls`.
4. Independently evaluate the contract's Limits; every logged call must map to
   a utility whose decision is `allow`, or that an approval bound to the
   pending action authorized.

Transports. `transport.type` names the source family (`openapi`, `mcp`, `a2a`).
Limits and budgets apply to every family identically. A runtime that has no
binding for a family must refuse an invocation of it before any call: the run
ends `failed` and nothing is sent for that utility.

The planner is deliberately trivial in v0.1: observe with the first read
utility in declaration order, propose the first mutation utility. Cases are
written against that planner.

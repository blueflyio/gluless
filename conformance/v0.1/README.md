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
| **VERIFY** `verify/` | Does a run record prove what it claims, offline? | `Verify(contract, record)` reaches `expect.verified` and fails exactly the checks in `expect.failed` |
| **COMPOSE** `compose/` | Does a composition document resolve to exactly the contract its refs name? | Resolution yields `expect.resolved` (refs in document order) and `expect.contract_ref`; a reject case fails closed with `expect.error` |

## SACT case

```json
{ "name": "...", "description": "...", "contract": { IR v0.1 document },
  "expect": "accept" | "reject", "code": "<violation code>" }
```

Violation codes (stable within v0.1):

| Code | Meaning |
|------|---------|
| `schema` | Structural: unknown key, enum value, `ir_version`, duplicate id, dangling `evidence_policy.required` |
| `limit.unparseable` | Rule is not a recognised form, its selector is malformed, or a budget names an unknown dimension (known: calls, wall_time_ms, spend, tokens, deadline) or a non-integer ceiling |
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
  "expect": { "status": "satisfied|blocked|waiting_for_approval|failed", "calls": ["<METHOD> <path>", ...],
              "plan_digests": ["sha256:<hex>", ...] (optional: the planning records, in order) } }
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

Observation: every read utility in declaration order (one `state_observation`
each, merged state as the claim of the last). The default planner is
goal-directed: from the permitted menu, the untried mutation with the highest
goal relevance that needs no approval, in declaration order. Every planning
decision is a digest-bound plan record; a case may pin `expect.plan_digests`
and both runtimes must produce exactly those. Cases are written against that
planner.

## VERIFY case

Added after v0.1.0 and additive: no SACT or DACT file changed.

```json
{ "name": "...", "description": "...", "contract": { IR v0.1 document },
  "record": { run record: RunStore snapshot (run_id, contract_ref, status, evidence[], approvals[], plan[], budget) },
  "head": "sha256:<hex>",   (optional: the ledger head pinned when the run ended)
  "signer": "did:key:z6Mk...",   (optional: the runtime identity required)
  "expect": { "verified": true | false, "failed": ["<CHECK>", ...] } }
```

The records were produced by the reference runtime, some then edited or
re-sealed the way a forger with no key would (every digest recomputed), some
malformed on purpose. The verifier opens no connection, and a malformed record
fails a check: it never raises or panics. It runs these checks, in this order, and a record
is verified only when all pass:

| Check | Re-derives |
|-------|------------|
| `RECORD` | The input is a run record |
| `CONTRACT_DIGEST` | `<id>@sha256:<hex>` of the given contract equals the record's `contract_ref` |
| `CONTRACT_VALID` | The contract has no SACT violation |
| `EVIDENCE` | Each item is well formed (`kind`, `digest`, `id` strings; `claim`, `source` objects with finite numbers only; `provenance` an object of strings) and its `digest` (IR canonical form over kind, claim, source, provenance) and `id` recompute; provenance names this run and contract ref and carries `evidence_format` `"3"` |
| `LEDGER` | The evidence is one hash chain: the first item's `provenance.prev` is the run's genesis (`Digest({"contract": ref, "run": run, "ledger": "genesis"})`), each later one's is the digest before it; the last digest equals the record's `ledger_head` and, when the case gives one, `head`. An empty `head` is no pin |
| `UNPROVEN` | Markers (`unproven <selector>` Limits, `unproven <expr>` Goals) are listed; fails when an UNPROVEN Goal is recorded satisfied or an UNPROVEN Utility was invoked |
| `SIGNATURE` | An `attestation` present names exactly this record (contract, run, ledger_head, status) and verifies for its `did:key` signer; when the case gives `signer`, that identity is required and an unsigned record fails |
| `AUTHORITY` | Every invoked utility (one per `state_observation` / `mutation_action`) is in the contract with the matching type; its `source.action` equals the action digest re-derived from `source.step` and `source.inputs`; it is `allow` under the Limits, or `approval_required` with an unused, approved Approval that names this contract, this utility and that action. An Approval counts only with exactly its IR keys plus `digest`, each of its declared type, and a digest that recomputes. Approvals are read from the ledger (`approval` evidence, one per applied Approval); the record's `approvals` list must equal them |
| `BUDGET` | `calls` and `spend` re-counted from the evidence within their ceilings; `tokens` re-summed from each invocation's `source.tokens` (every invocation but the last must have started under the ceiling); `wall_time_ms` and `deadline` (last invocation instant) as recorded |
| `PLAN` | Each planning record's digest |
| `COMPLETION` | The record ends with an `evidence_check` naming a `state_observation` in the record with no mutation after it |
| `GOALS` | Every goal holds on that observation's claim |
| `EVIDENCE_POLICY` | Each required assertion, re-evaluated on that claim plus the check's `response` facts, matches the recorded result and holds |
| `STATUS` | The record's status is `satisfied` |

## COMPOSE case

Added after v0.1.1 and additive: no SACT, DACT or VERIFY file changed.

```json
{ "name": "...", "description": "...",
  "document": { composition 0.2 document, every ref defined inline in "definitions" },
  "expect": { "resolved": ["<ref>", ...], "contract_ref": "<id>@sha256:<hex>" } | { "error": "<code>" } }
```

A ref is `<kind>://<name>@sha256:<hex>` with kind `goal`, `limit`, `utility` or
`evidence_requirement`; the hex is the IR canonical digest of the node (the
same form behind every other digest). Resolution produces an IR 0.1 contract
whose identity is computed over resolved content. Cases are self-contained so
no store is required; a runtime with a content-addressed store resolves the
same way from `<hex>.json` files. Error codes (stable within composition 0.2):

| Code | Meaning |
|------|---------|
| `malformed` | Not a composition document: unknown key, wrong `composition_version`, ref outside the grammar, `definitions` key that is not a ref |
| `not_found` | A ref with no definition and no store entry |
| `kind_mismatch` | A ref of one kind in another kind's list |
| `digest_mismatch` | The named content does not hash to the ref's hex |
| `invalid_node` | The content is not a valid node of that kind, or the resolved contract is not valid IR 0.1 |

In the DACT harness, a runtime also verifies its own persisted record after
every case: it verifies exactly when the run ended `satisfied`.

Regenerate with `python sdk/python/tests/fixtures/make_verify_cases.py`.

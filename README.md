# GluLess

**GLU = Goal · Limits · Utilities**

> The contract is the program. Proven done — not glue.

## Concept

A **`.glu` file** is an executable acceptance contract: it names an outcome (**Goal**), the authority that may be used (**Limits**), the capabilities that may satisfy it (**Utilities**), and what counts as proof (**evidence**).

**GluLess** is the language + runtime that parses that contract, authorizes Utilities under Limits, executes them, and evaluates evidence. It exists to stop agent work from decaying into glue scripts, prompt-only “done,” and unverified side effects.

It is **not** a Gas City Formula, not a seventh primitive, and not a `city.toml` key. Gas City already owns Agent / Bead / Formula / Rig / Pack / Event ([docs.gascity.com](https://docs.gascity.com/)). GluLess attaches as:

| Layer | Role |
|-------|------|
| **`.glu` + CLI** | Acceptance contract + `gluless prove` |
| **Pack** (`pack/`) | CONFIGURES — import into a city |
| **Formula** (`gluless-prove`) | HOW — Formula v2 `[steps.check]` runs the CLI |

**Proven Done** means the CLI (or pack check) reports `PROVEN=YES`: parse → authorize → execute → goal evaluation all pass against a real or mock Utility surface, with observable evidence — not a chat claim.

```text
.glu (Goal + Limits + Utilities + evidence)
        │
        ▼
  gluless prove  ──►  RESOLVE → AUTHORIZE → EXECUTE → VERIFY
        │
        ▼
   PROVEN=YES | blocked | waiting_for_approval | failed
```

Language / IR detail: [docs/gluless-specification.md](docs/gluless-specification.md).  
Status and phases: [docs/PLAN.md](docs/PLAN.md).  
Ownership boundary: [OWNERSHIP.md](OWNERSHIP.md).

---

## How it works

### Goal

What must become true — an outcome, not a procedure.

### Limits

What governs execution. Capability availability does not imply permission.

Evaluation is **declaration order, last match wins**. Selectors are exact (no substring matching): `*`, `Work.*`, a full utility id, a bare final segment, a side-effect class, or a utility type.

`require approval for <selector>` stops with `waiting_for_approval` and reports the pending action's digest. `GluLessRuntime.resume` continues only with an Approval bound to that exact contract digest and action, once.

Utilities with side effect `unknown` are denied unless a Limit names them.

### Utilities

Stable capability ids from OpenAPI operations, MCP tools (`<Ns>.tools.<tool>`, annotations untrusted by default) and A2A agent skills (`<Ns>.skills.<skill>`, unknown effect unless declared). One Limit set governs all of them. Contracts name ids; the runtime binds transport, and executes all three: OpenAPI over HTTP, MCP tools over Streamable HTTP (`gluless[mcp]`) and A2A skills over JSON-RPC (`gluless[a2a]`).

### Example

[`pack/assets/contracts/services-healthy.glu`](pack/assets/contracts/services-healthy.glu):

```glu
goal ServicesHealthy {
    target:
        services.healthy == true

    limits:
        deny *
        allow Monitoring.services.list

    utilities:
        Monitoring.services.list

    evidence:
        response.status == 200
        response.schema valid
        services observed
}
```

### Runtime pipeline

```text
Intent → .glu / IR → Runtime
  RESOLVE   OpenAPI → UtilityRegistry / bind declared ids
  FILTER    Goal-relevant candidates
  AUTHORIZE Limits (last match wins)
  EXECUTE   Permitted Utilities (OpenAPI over HTTP, MCP tools/call, A2A SendMessage)
  VERIFY    Evidence + goal predicate → Result
```

Shipped EXECUTE: OpenAPI over HTTP, and MCP `tools/call` over Streamable HTTP through the upstream MCP SDK, and A2A `SendMessage` (v1.0, or `message/send` for v0.3 agents) through the upstream A2A SDK. MCP and A2A calls go only to the server their source declared, with that server's own headers. A2A names the skill through the GluLess A2A extension (`metadata[<extension uri>].skill`).

Result statuses: `satisfied | blocked | waiting_for_approval | failed`.

---

## Status

| Capability | State |
|------------|--------|
| `.glu` parser → `models.py` IR | **Done** (syntax only; no semantic validator) |
| Canonical IR schema (`api/contract.schema.json`, generated from `models.py`) | **Done** |
| OpenAPI Utility importer | **Done** |
| MCP Utility importer (`tools/list`) | **Done** (import, Limits and execution over Streamable HTTP) |
| A2A Utility importer (Agent Card) | **Done** (import, Limits and execution over JSON-RPC, v1.0 and v0.3) |
| Limits evaluator (last match wins) | **Done** |
| HTTP executor + SHA-256 evidence digests | **Done** |
| CLI `gluless prove` + pack check `assets/scripts/checks/gluless-check` | **Done** |
| Pack + Formula `gluless-prove` | **Done** |
| Vertical: `ServicesHealthy` (mock + pytest) | **Done** (Phase 2) |
| GitLab Goal / OpenAPI utility projection | **Blocked** (Phase 3) |

Honest gaps: planner beyond first READ/MUTATION.

---

## Plan

See **[docs/PLAN.md](docs/PLAN.md)** for phases, acceptance criteria, and blockers.

Next operator-visible slice: Phase 3 — a GitLab-shaped Goal under Limits — blocked until a GitLab OpenAPI (or equivalent) Utility surface exists to import. Do not invent glue to fake it.

---

## How to run

```bash
cd sdk/python && python3 -m pip install -e '.[dev]'
cd ../..

python3 -m gluless prove \
  --contract pack/assets/contracts/services-healthy.glu \
  --openapi api/openapi.yaml \
  --mock

./pack/assets/scripts/checks/gluless-check
cd sdk/python && python3 -m pytest

# Second runtime (Go), same conformance suite
cd sdk/go && go test ./...
```

- Only CLI subcommand today: **`prove`**.
- Parse in code: `from gluless import parse, parse_file`.
- `--mock` / empty `--base-url` → ephemeral all-healthy Monitoring mock.
- Live API: `GLULESS_BASE_URL` / `--base-url`.

Pack check inputs: under Gas City, the formula vars `contract`, `openapi` and
`base_url`, read from the judged bead's metadata; outside it, `GLULESS_CONTRACT`,
`GLULESS_OPENAPI` and `GLULESS_BASE_URL`. Always argv, never `sh -c`. Defaults:
`pack/assets/contracts/services-healthy.glu`, `api/openapi.yaml`, ephemeral mock.

---

## Gas City pack

```text
pack/
  pack.toml
  formulas/gluless-prove.toml           Formula v2 + [steps.check] exec
  assets/scripts/checks/gluless-check   check entrypoint
  assets/contracts/*.glu
  assets/prompts/prove.md
```

- Import the pack. **Do not** add `[[gluless]]` to `city.toml`.
- **Do not** fork Gas City or invent a seventh primitive.
- Pack CONFIGURES; Formula invokes GluLess at check time.

Operator notes: [`pack/README.md`](pack/README.md).

---

## Non-goals

- Not a Formula language and not a replacement for Gas City orchestration
- Not Cedar / ContractPlane / OPA (Limits bind; they do not replace policy engines)
- Not a general workflow engine, secrets store, or UI framework
- Not “more glue to make agents look done”

---

## License

Apache License 2.0. See [LICENSE](LICENSE).

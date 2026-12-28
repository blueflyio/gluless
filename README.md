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

### The IR is the language

The `.glu` text is one projection. The canonical program is the IR: a typed graph
of Goal, Limits, Utilities and evidence requirements defined in
[`sdk/python/gluless/models.py`](sdk/python/gluless/models.py), published as
[`api/contract.schema.json`](api/contract.schema.json) (generated, drift-gated in
CI, frozen at v0.1.0). Every contract has a content-addressed identity,
`<id>@sha256:<hex>`, and approvals bind to that digest, so an agent can emit,
diff, sign and verify a contract without anyone reading it as source.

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
        all services: status == healthy

    limits:
        deny *
        allow Monitoring.services.list

    utilities:
        Monitoring.services.list

    evidence:
        response.status == 200
        response.schema valid
        exists services
}
```

### Runtime pipeline

```text
Intent → .glu / IR → Runtime
  RESOLVE   Import OpenAPI / MCP / A2A → Utilities; bind declared ids
  VALIDATE  Static checks (selectors, goals, evidence, budgets) before any call
  AUTHORIZE Limits (last match wins)
  EXECUTE   Permitted Utilities (OpenAPI over HTTP, MCP tools/call, A2A SendMessage)
  VERIFY    Evidence + goal predicate → Result
```

Shipped EXECUTE: OpenAPI over HTTP, and MCP `tools/call` over Streamable HTTP through the upstream MCP SDK, and A2A `SendMessage` (v1.0, or `message/send` for v0.3 agents) through the upstream A2A SDK. MCP and A2A calls go only to the server their source declared, with that server's own headers. A2A names the skill through the GluLess A2A extension (`metadata[<extension uri>].skill`).

Result statuses: `satisfied | blocked | waiting_for_approval | failed`.

---

## Status

`v0.1.0` is released (IR v0.1 frozen). Gates G0, G1, G3 and G4 are met; G2 waits on the live Factory run. Detail: [docs/PLAN.md](docs/PLAN.md).

| Capability | State |
|------------|--------|
| `.glu` parser and static validator (`validate.py`) → IR | Done |
| Canonical IR schema (`api/contract.schema.json`, generated, frozen at v0.1.0) | Done |
| Utility importers: OpenAPI, MCP (`tools/list`), A2A (Agent Card) | Done, one Limit set across all three |
| Execution: OpenAPI over HTTP; MCP and A2A through the upstream SDKs | Done |
| Limits (last match wins), approvals bound to the contract digest, budgets | Done |
| Goal language, response validation, evidence policy | Done |
| CLI `gluless prove` and pack check, run through the runtime | Done |
| Offline proof check `gluless verify` (Python and Go `Verify`) | Done: re-derives a run's verdict from its record and the contract, no network; evidence and approvals form a hash-chained ledger whose head `prove` prints |
| Authority surface `gluless surface` (Python and Go `ComputeSurface`) | Done, plus conformance SURFACE family (5 cases, byte-identical lines): before any run, every Utility with its decision (allow, approval, deny), effect class, the limit that decided it, autonomous mutations and budget ceilings; same evaluator the runtime uses; both runtimes render byte-identical reports |
| Authority diff `gluless diff` (Python and Go `Diff`) | Done: the Contract Decision Record between two contracts, computed over their authority surfaces: Utilities added, removed or changed with `WIDENS` first, budget, Goal and evidence changes; `--fail-on-widening` exits 2 as a CI gate; byte-identical in both runtimes |
| NSS projection `gluless render` | Done: canonical `.glu` from the IR, round trip proven by digest (`ROUNDTRIP=EXACT`) or every loss named (`LOSS ...`); `--check` exits 2 unless exact. IR JSON in is the primary path; `.glu` is the audit projection |
| Budgets: tokens and deadline | Done (Python and Go): `budget tokens <n>` metered from response usage, recorded in evidence and re-summed by verify; `budget deadline <epoch_ms>` judged on the wall clock before every invocation; 3 DACT cases |
| Observation across every READ | Done (Python and Go): all READ Utilities observed in declaration order before judging and after each mutation, each on the ledger; a Goal can span systems; 2 DACT cases |
| Goal-directed planner by default (Python and Go) | Done: menu of permitted mutations, ranked untried > goal relevance > no approval > declaration order; every decision a digest-bound plan record; 17 DACT cases pin plan digests and both runtimes reproduce them |
| Composition by Reference (`gluless publish`, `gluless resolve`, `api/composition.schema.json`) | Done (Python and Go `ResolveComposition`): Goals, Limits, Utilities and EvidenceRequirements referenced as `<kind>://<name>@sha256:<hex>`, resolved from inline definitions or a content-addressed store into a frozen IR 0.1 contract; digest mismatch fails closed; conformance COMPOSE family (8 cases) passed by both runtimes |
| Signed run records and UNPROVEN marker | Done (Python and Go): Ed25519 `did:key` attestation over (contract, run, ledger_head, status), `gluless keygen`, `verify --signer`; `unproven <selector>` Limits and `unproven <expr>` Goals block autonomous execution before I/O and are reported by surface and verify |
| Conformance suite v0.1 (24 SACT, 30 DACT, VERIFY, COMPOSE and SURFACE families) | Done |
| Second runtime (Go, `sdk/go`) passing conformance v0.1 | Done (OpenAPI; refuses MCP and A2A before any call) |
| Production run in Factory via `gluless-prove` (G2) | Waiting on the Factory deploy |

The planner stays trivial on purpose: observe with the first read, propose the first mutation.

---

## How to run

```bash
cd sdk/python && python3 -m pip install -e '.[dev]'
cd ../..

python3 -m gluless prove \
  --contract pack/assets/contracts/services-healthy.glu \
  --openapi api/openapi.yaml \
  --mock

# Keep the run record, then re-check the proof later with no network
python3 -m gluless prove --contract pack/assets/contracts/services-healthy.glu \
  --openapi api/openapi.yaml --mock --record /tmp/gluless-runs
python3 -m gluless verify --contract /tmp/gluless-runs/<run>.contract.json \
  --record /tmp/gluless-runs/<run>.json --head <LEDGER_HEAD printed by prove>
# Without --head the LEDGER line says "unpinned": edits are caught, but a record
# re-sealed end to end is not. Keep LEDGER_HEAD where the record's holder can't rewrite it.

# What could this contract do? Read before approving it; no network, exit 1 if the contract is invalid
python3 -m gluless surface --contract pack/assets/contracts/services-healthy.glu --openapi api/openapi.yaml
python3 -m gluless surface --contract /tmp/gluless-runs/<run>.contract.json --json

# Pack check: needs a live API, never the mock (an empty base_url exits 78)
GLULESS_BASE_URL=http://127.0.0.1:8000/v0 ./pack/assets/scripts/checks/gluless-check

cd sdk/python && python3 -m pytest

# Second runtime (Go), same conformance suite
cd sdk/go && go test ./...
```

- CLI subcommands: **`prove`** (judge the world now) and **`verify`** (re-check a recorded proof offline; prints one `CHECK=PASS|FAIL` line per check, then `VERIFIED=YES|NO`; exit `0` verified, `1` not, `78` misconfigured).
- Parse in code: `from gluless import parse, parse_file`.
- `--mock` → ephemeral all-healthy Monitoring demo mock. Never implied: an empty `--base-url` exits 78.
- Live API: `GLULESS_BASE_URL` / `--base-url`.

Pack check inputs: under Gas City, the formula vars `contract`, `openapi` and
`base_url`, read from the judged bead's metadata; outside it, `GLULESS_CONTRACT`,
`GLULESS_OPENAPI` and `GLULESS_BASE_URL`. Always argv, never `sh -c`. Defaults:
`pack/assets/contracts/services-healthy.glu` and `api/openapi.yaml`. There is no
default base_url: the check never proves against the demo mock.

Exit status (CLI and pack check): `0` proven, `1` ran but not proven, `75` the API
or bead store was unreachable (no verdict), `78` cannot run as configured.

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

## Releases

Work flows feature branch → `release/v0.1.x` → `main`, each step by pull request
behind the same verify gate (lint, IR drift gate, Python and Go conformance).
A merge to `release/v0.1.x` tags `v<version>-dev.<run>`; a merge to `main` tags
`v<version>-rc.<run>` and publishes a pre-release; **Stamp release** on `main`
publishes `v<version>`. Pin the pack to a tag, not a branch. Detail:
[docs/RELEASING.md](docs/RELEASING.md).

---

## Non-goals

- Not a Formula language and not a replacement for Gas City orchestration
- Not Cedar / ContractPlane / OPA (Limits bind; they do not replace policy engines)
- Not a general workflow engine, secrets store, or UI framework
- Not “more glue to make agents look done”

---

## License

Apache License 2.0. See [LICENSE](LICENSE).

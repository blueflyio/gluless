# GluLess language reference (v0.1)

Product thesis and plan live in [README.md](../README.md) and [PLAN.md](PLAN.md). This file is the **language / IR** reference only — not a second manifesto.

## Source of truth

The IR (JSON, `api/contract.schema.json`) is the source: it is what is
digested, signed, executed and verified, and what every CLI command accepts
directly. A `.glu` file is a projection for people and audit: `gluless render`
emits canonical text from the IR and proves the round trip by digest
(`ROUNDTRIP=EXACT`), or names each thing the text cannot carry (bindings,
ids, descriptions, versions, costs, evidence policy). `gluless parse`-style
authoring remains available; nothing downstream reads text.

## What a `.glu` file is

A declarative acceptance contract with four authored parts:

| Part | Meaning |
|------|---------|
| **Goal** | Outcome that must become true (`target:`) |
| **Limits** | Allow / deny / require-approval selectors (declaration order, last match wins) |
| **Utilities** | Named capabilities the runtime may bind and call |
| **evidence** | Predicates that must hold for Proven Done |

Standalone `limits { … }` blocks are supported by the parser.

## Computational pipeline

```text
.glu → parse → IR (models.py)
     → static validation (validate.py)
     → import OpenAPI / MCP / A2A → Utilities
     → authorize (Limits)
     → execute (HTTP binding; MCP and A2A through upstream SDKs)
     → verify (evidence + goal) → Result
```

Gas City does not reimplement this pipeline. Pack CONFIGURES; Formula `gluless-prove` `[steps.check]` execs the CLI.

## Limits (operators)

Selectors (exact match, not substring):

- `*` — all
- `Namespace.*` — namespace prefix form used in contracts
- Full utility id (`Monitoring.services.list`)
- Bare final segment / side-effect class / utility type where supported by the evaluator

Rules:

- `deny` / `allow` / `require approval for <selector>`
- Last matching rule wins
- Side effect `unknown` does not inherit `create` authority; deny unless named

`waiting_for_approval` stops the run before the invocation and reports a
`pending_approval`: the contract ref (`<id>@sha256:<hex>`) and the digest of
the exact action (contract, run, step, kind, utility, inputs). Run state is
persisted through a `RunStore` (`FileRunStore` writes `$GLULESS_HOME/runs`).
`GluLessRuntime.resume(approval, store, ...)` continues only when the Approval
names that exact contract and action and the runtime holds the same contract;
otherwise it raises `ApprovalBindingError` before any I/O and the run stays
waiting. An approval is single-use (consumed and persisted before the action is
sent), the run re-observes before acting, changed inputs need a new approval,
and a denied approval ends the run `blocked`.

### Budgets (Budget As Type)

A budget is a Limit, so it lives in the same list and the same digest:

    budget calls <n>          at most n invocations, observations included
    budget wall_time_ms <n>   at most n ms of active run time (approval waits excluded)
    budget spend <n>          sum of Utility.cost over invocations
    budget tokens <n>         sum of tokens the responses report (usage.total_tokens, or
                              input_tokens + output_tokens); metered after each call and
                              enforced before the next: once used >= n nothing else runs
    budget deadline <epoch_ms> absolute wall-clock instant; checked before every invocation,
                              approval waits included (wall_time_ms excludes them)

A budget is checked before every invocation and charged when the call is
attempted, so an exhausted budget stops the run before the call and the run
ends `blocked`. Tokens cannot be known before a call, so a tokens budget
bounds the run to the ceiling plus at most one invocation's own usage; the
usage each response reported is recorded in that invocation's evidence
source (`tokens`) so a verifier re-sums it. A deadline is judged on the wall
clock; the record keeps the instant of the last invocation. Under a spend budget a utility with undeclared cost (`null`)
is refused. One dimension declared twice is `budget.conflict`; budgets do not
take part in last-match-wins. Wall time also caps each call's timeout. Use is
persisted with the run, survives approval resume and is reported in
`Result.budget` as `{dimension: {limit, used}}`. The OpenAPI importer reads
`x-gluless-cost` (non-negative integer) into `Utility.cost`.

## Utilities

Today: OpenAPI operations annotated with:

```yaml
x-gluless-name: Monitoring.services.list
x-gluless-type: read          # read | mutation
x-gluless-side-effects: none  # none | create | update | delete | external_message | unknown
x-gluless-exclude: true       # do not import
```

Three importers produce the same Utility IR, so one Limit set decides across all of them:

- OpenAPI: `importers/openapi.py`, from the annotations above.
- MCP: `importers/mcp.py`, from a server's `tools/list` (`<Ns>.tools.<tool>`).
- A2A: `importers/a2a.py`, from an Agent Card (`<Ns>.skills.<skill>`).

MCP tools and A2A skills import as MUTATION with side effect `unknown` unless their author declares otherwise, so they are denied until a Limit names them. Execution: OpenAPI over HTTP (`bindings.py`); MCP and A2A through the upstream MCP and A2A SDKs (`mcp_binding.py`, `a2a_binding.py`, the `mcp` and `a2a` extras). GluLess owns no transport.

## Goal language

Goals and evidence assertions share one deterministic language
(`gluless.goals`), parsed in `contract.validate` before any I/O:

```text
conj   pred (("and" | newline) pred)*
pred   path OP literal          OP: == != < <= > >=
     | exists path              path resolves (value may be null)
     | path observed            evidence spelling of exists
     | path valid               <path>.valid is exactly true (response.schema valid)
     | all path: pred           path is a NON-EMPTY list; pred holds for each element
literal  number | "string" | 'string' | true | false | null | bareword
```

No coercion: numbers equal only numbers, booleans only booleans, strings only
strings; ordering compares numbers only; a path that does not resolve makes its
predicate false (including `!=`); `all` over an empty list is false.

## Observation

Every READ Utility is observed, in declaration order, before the Goals are
judged, and again after every mutation. Each observation is an invocation:
authorized under the Limits, budgeted, and recorded on the ledger as a
`state_observation` whose claim is the state merged so far, so the last
observation's claim is the complete picture the Goals are judged on. A Goal
that spans two systems therefore needs two READ Utilities, nothing more. The
response facts the evidence assertions read (`response.status`,
`response.schema valid`) are those of the last observation.

## Planning (next valid action)

The runtime asks a planner (`gluless.planner`) for one action per step and
owns everything else. The planner sees a menu of the mutations the Limits
permit (`allow`, or `approval_required`); a denied Utility is never on it, so
no planner can propose it (CNA). The chosen action is authorized again before
it is sent, so a planner's choice is never the policy decision (MOPD). A
proposal off the menu fails the run before any I/O. When the Limits permit no
mutation, the runtime authorizes the first one anyway and the Limit that
denies it blocks the run (conformance: `denied-mutation-is-never-proposed`,
`deny-blocks-mutation`).

| Planner | Choice |
|---------|--------|
| `first` (default, both runtimes) | First permitted mutation in declaration order |
| `goal-directed` | Untried in this run first, then goal relevance, then no approval needed, then declaration order |
| `CallablePlanner(choose)` | Any external chooser, a model included, picking from the menu |

Goal relevance is read from data already in the IR: a mutation whose declared
2xx response schema names the paths an unmet Goal reads scores higher. It
ranks; it never authorizes or proves. Every decision is recorded on
`Result.plan` with the menu offered, the choice, the unmet goals and a digest
(declared nondeterminism). Plan records are events, never evidence, and they
persist across an approval resume.

## Evidence-Backed Completion

A run is `satisfied` only when, on one observation made after the last
mutation, every Goal holds and every EvidenceRequirement the policy requires
holds. Evidence assertions are evaluated over the observed state plus
`response` (`status`, `schema.valid`) of that observation. If Goals hold but
the state was not re-observed, or required evidence fails, the run is `failed`,
not done. Each completion writes an `evidence_check` record naming the
observation it judged; every evidence record carries `provenance.contract_ref`
(`<id>@sha256:<hex>`) inside its digest.

## Evidence & Result

Evidence clauses in the Goal (e.g. `response.status == 200`, `exists services`) are evaluated after execution. A clause outside the goal language fails static validation, so `prove` stops at PARSE.

### Response validation

Every HTTP invocation is checked against the Utility's `transport.responses`
(`gluless.responses`): the status selects a schema (exact code, then range
such as `2XX`, then `default`) and the body is validated with JSON Schema
2020-12 (OpenAPI 3.0 `nullable` is honoured). An undeclared status, a body that
does not validate, no declared responses, or an unresolvable `$ref` all fail
the invocation closed: the body never reaches world state and the run ends
`failed`. The invocation record carries `response_valid`, `response_matched`
and any `response_errors`. `response.schema valid` is this check.

`Result.status`: `satisfied | blocked | waiting_for_approval | failed`.

CLI prove path prints stage lines (`PARSE=PASS`, …, `PROVEN=YES`).

## IR

The IR has exactly one hand-authored definition: the Pydantic v2 models in
`sdk/python/gluless/models.py`. `api/contract.schema.json` (JSON Schema
2020-12) is **generated** from those models and checked in so that consumers
without Python — the Go and TypeScript SDKs — read a language-neutral contract
rather than reimplementing one.

```text
sdk/python/gluless/models.py   authored      ← change the IR here
        │  python -m gluless.schema --write
        ▼
api/contract.schema.json       generated     ← never hand-edit
```

`tests/test_ir_schema.py` fails if the checked-in file stops matching the
models, so the two cannot drift. `python -m gluless.schema --check` is the same
gate for CI.

### IR v0.1.0 is frozen

v0.1.0 is the public contract. `tests/test_ir_freeze.py` pins the sha256 of
both generated schemas (`api/contract.schema.json`,
`api/approval.schema.json`). Any change to `models.py` that changes a schema
is a new IR version (new `IR_VERSION`, new `$id`s, new pin), never an edit of
0.1.0. A document whose `ir_version` is not `"0.1.0"` is rejected.

Structural rules the models enforce (fail closed, before any I/O):

- undeclared keys anywhere are rejected (`additionalProperties: false`)
- duplicate `id` among utilities, goals, limits or evidence requirements
- `evidence_policy.required` naming an undeclared requirement

Shape: `Contract{ id, ir_version, goals[], limits[], utilities[],
evidence_requirements[], evidence_policy }`, where a `Utility` carries `id`, `namespace`,
`name`, declared `type` and `side_effects`, a `transport`, `auth`, and
`provenance`. Every node sets `additionalProperties: false`: an undeclared key
in a serialized IR document is an error, because the IR carries authority
decisions and must fail closed the way the Limit evaluator does.

`provenance` records where a Utility came from and is **never** consulted for
authority. `cost` is the declared spend per invocation in the integer units a
`budget spend` Limit counts; `null` means undeclared, which fails closed under a
spend budget.

`evidence_policy` says what suffices for completion: `required` lists the
EvidenceRequirement ids that must hold (`null` = all declared). Re-observing
state after the last mutation, and binding evidence to the contract digest, are
runtime invariants rather than policy switches.

Every digest GluLess emits (contract, approval, action, plan, evidence) is
`sha256:` plus the hex SHA-256 of one canonical form: JSON, keys sorted, no
insignificant whitespace, UTF-8, non-ASCII kept. An evidence `id` is
`evidence:` plus the first 16 hex digits of its digest; `observed_at` is not
covered. The `source` of a `state_observation` or `mutation_action` carries
the invocation's `step`, `inputs` and `action` (the digest an approval binds
to); an `evidence_check` claim carries the `observation` it judged and the
`response` facts its assertions read; an applied Approval is itself evidence
(kind `approval`, claim = the Approval with its digest). Every evidence
item's `provenance` carries `evidence_format: "3"`, covered by its digest: the
version of this digest rule (format 2 had no `prev` chain; records before
`gluless verify` carry no marker). `verify` fails any other format at
EVIDENCE and `resume` refuses a snapshot holding one with
`ApprovalBindingError` before any I/O (re-run the contract), so an old record
is refused, never misread or mixed. Numbers in records compare as JSON parses
them: integer literals exactly, never rounded through float64 (so
`9007199254740993 != 9007199254740992` in every runtime), up to 4300 digits
(CPython's limit; a longer literal is refused in every runtime). Budget
ceilings are ASCII digits of any length, held as int64 (a larger one counts as
2^63-1), and spend is summed exactly against them. `resume` also refuses,
before any I/O, a snapshot whose `evidence` is not a list or whose step or
budget counters are not integers.
Evidence is also a hash chain: `provenance.prev` is the previous item's digest
(the first item's is the run's genesis digest over contract ref and run id),
and the last digest is the run's `ledger_head`. With these, a run record can be
re-judged offline by `gluless verify` (checks listed in
`conformance/v0.1/README.md`); with the `ledger_head` published when the run
ended (`--head`), a dropped, inserted, reordered or re-sealed evidence item or
approval is detected. Pinned and unpinned verification are not equally strong.
Without `--head`, verify proves only that the record is one consistent chain.
It catches an edited, dropped or reordered item, but not a forger who re-seals
every item and the record's own `ledger_head`. The LEDGER line then says
`unpinned`, and the verdict is only as trustworthy as the record's custody.
Publish `LEDGER_HEAD` somewhere the record's holder cannot rewrite, and verify
against it. Plan records and recorded wall time sit outside the
chain: plans are never proof, and wall time is self-reported. Digests make a record tamper-evident against
its contract, not signed: that the observation is what the capability returned
is still trusted.

### Evidence format: version and legacy policy

`provenance.evidence_format` names the rule that produced an evidence digest.
It is separate from `ir_version`, which versions the contract schema.

| Format | Written by | Digest rule |
|---|---|---|
| (no marker) | runtimes before `gluless verify` | legacy hex digest over the older evidence form |
| `"2"` | #57 (offline verify, before the ledger) | same rule without `prev` |
| `"3"` | this runtime | `sha256:` + IR canonical form over kind, claim, source, provenance; source = `utility` + `step`, `inputs`, `action`; provenance carries `prev` (hash chain) |

Policy, in both runtimes:

1. A runtime writes exactly one format, and every item it writes carries it.
2. `verify` accepts only that format. Any other value, a missing marker, or a
   non-string is an EVIDENCE failure. A legacy record is never re-hashed under
   the new rule, because that would make an unverifiable record look verified.
3. `resume` refuses a snapshot holding any other format with
   `ApprovalBindingError`, before any I/O, and the run stays waiting. One
   record never mixes formats.
4. There is no migration. Converting a record means recomputing its digests,
   which is exactly what a forger does. A legacy record stays a historical
   artifact; to get a verifiable record, re-run the contract.
5. Any change to what an evidence digest covers bumps the format in the same
   change, with a conformance case showing that the previous format is refused.

`Approval{ contract, action, utility, decision, approver, reason, ir_version }`
is the approval record (`api/approval.schema.json`). `contract` is
`<id>@sha256:<hex>`; `action` is the digest of the exact pending action the
runtime reported with `waiting_for_approval`. An approval naming any other
contract or action authorizes nothing.

Why Pydantic: `ag-ui-protocol` already requires it, so it adds no dependency;
it both validates instances and emits JSON Schema, so one definition serves the
runtime and the published contract.

### Identity of an imported Utility

`id` is `<namespace>.<resource>.<action>`; it is what a Limit selector targets,
so duplicates are a fail-closed import error. Parameter segments are normally
erased (`/city/{name}` and `/city/{id}` name the same capability). Where that
erasure is ambiguous — `/agent/{base}` and `/agent/{dir}/{base}` both reduced
to `agent.read` — the tie-break is a property of the path alone:

> a parameter segment that is **not** immediately preceded by a literal segment
> contributes its name to the action.

So `/agent/{dir}/{base}` is `agent.read.base`, while every path whose
parameters each follow a literal segment is unchanged. `x-gluless-name`
overrides identity outright.

For a document you do not own (an upstream API), identity is declared in a
sidecar passed to the importer as `name_overrides`, keyed by
`"<METHOD> <path>"`. It is applied exactly as `x-gluless-name` would be and is
recorded in `provenance.identity_source` (`derived` | `x-gluless-name` |
`override`). The tie-break above is the only rule the importer applies on its
own; it never invents a further disambiguation.

A Contract's identity for approval, evidence and delegation is its content
digest: `sha256` over the canonical JSON form (sorted keys, no insignificant
whitespace) of the IR document (`gluless.ir.digest`). `<id>@<digest>` names
one exact contract.

## UNPROVEN

A marker, not a decision. It lives in existing fields so IR 0.1 stays frozen:

```text
limit:  unproven <selector>        the selected Utilities are UNPROVEN
goal:   unproven <expression>      the Goal is UNPROVEN (it still parses and evaluates as <expression>)
```

A contract carrying an UNPROVEN Goal never starts: the run ends `blocked`
before any I/O. An UNPROVEN Utility is refused when proposed, before anything
is sent. `gluless surface` reports the markers (`SURFACE ... unproven=N`,
`UNPROVEN autonomous execution refused: ...`, an `UNPROVEN (N)` group), and
`verify` runs an `UNPROVEN` check that fails when an UNPROVEN Goal is recorded
as satisfied or an UNPROVEN Utility was invoked. Removing the marker is a
contract change and changes the contract digest.

## Attestation (signed run records)

The ledger head is an integrity digest. An attestation binds it to a runtime
identity: an Ed25519 signature (`cryptography` in Python, `crypto/ed25519` in
Go, no custom crypto) as a W3C `did:key` (multicodec `0xed01`, base58btc) over
the IR canonical form of

```json
{"contract": "<id>@sha256:<hex>", "run": "<run id>", "ledger_head": "sha256:<hex>", "status": "<status>"}
```

carried on the record as `attestation: {signer, payload, signature}`
(signature base64url, no padding). A runtime signs when
`GLULESS_SIGNING_KEY_FILE` names a 32-byte seed (`gluless keygen` writes one;
the operator resolves it from a secret store, never the repository). `verify`
runs a `SIGNATURE` check: an attestation present must name exactly this record
and verify for its signer; `--signer did:key:...` additionally requires that
identity, and an unsigned record then fails.

## Composition by Reference (IR 0.2 composition documents)

A contract is assembled from shared parts, never by copying them. A
composition document (`composition_version: "0.2.0"`, schema
`api/composition.schema.json`) lists Goals, Limits, Utilities and
EvidenceRequirements either inline or as refs:

```text
<kind>://<name>@sha256:<hex>      kind = goal | limit | utility | evidence_requirement
```

The name is for people; the hex binds the content: it is `gluless.ir.digest`
of the node, the same canonical form every other GluLess digest uses. A ref
resolves from the document's own `definitions` map first, then from a
content-addressed store directory (`<hex>.json`). Resolution fails closed on a
missing ref, a kind mismatch, invalid content, or a digest that does not match.

Resolution produces an ordinary IR 0.1.0 Contract. The runtime, the verifier,
the conformance suite and the second runtime see only resolved contracts, so
IR 0.1 stays frozen and the contract digest is computed over resolved content:
two documents that reference the same parts have the same contract identity.

```text
gluless publish --kind limit --name org.prod-safety --node limit.json --refs ./refs
gluless resolve --document deploy.json --refs ./refs --out deploy.contract.json
```
## Authority diff (Contract Decision Record)

`gluless diff` compares two contracts by their authority surfaces, not their
text. A Utility change `WIDENS` when authority grew: added and not denied, or
`deny`/`unproven` to `approval_required` to `allow`. Widening changes render
first; renames of Limits that leave every decision unchanged are not changes
(the digest still moves and both refs are printed). Budgets, Goals and
required evidence are diffed by value. `--fail-on-widening` exits 2.

## Static validation and conformance

`gluless.validate` is the static authority check (SACT). It runs in the
runtime's `contract.validate` step, before any I/O, and reports violations with
stable codes: `limit.unparseable`, `limit.selector_unmatched` (an exact id,
`Ns.*` prefix or bare word naming no declared utility; effect classes and
utility types are categories and may be empty), `utility.unresolved` and
`utility.effect_type_mismatch` (a `read` utility declaring a mutating effect).
Structural errors from the models are code `schema`.

Observations are invocations: the runtime authorizes the read it observes with
exactly as it authorizes a mutation.

The language-neutral suite in [conformance/v0.1](../conformance/v0.1/README.md)
pins both static (SACT) and dynamic (DACT: no run sent an unauthorized
invocation, judged from the capability server's own call log) behaviour.

## Non-negotiables (short)

- Limits are deterministic; models do not self-authorize
- Utilities are named capabilities, not ad hoc shell
- Completion requires evidence (`PROVEN=YES`), not a verbal claim
- GluLess is not a Gas City primitive; do not fork Gas City to “add GluLess”

## Upstream composition

OpenAPI, MCP, A2A, AG-UI, Cedar/OPA, secrets, and workflow engines remain upstream owners. GluLess imports or binds; it does not replace them ([OWNERSHIP.md](../OWNERSHIP.md)).

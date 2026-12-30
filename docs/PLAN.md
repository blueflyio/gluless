# GluLess — Status & Plan

Product thesis (one place): [README.md](../README.md). This file is the phased plan only.
Work state (open, blocked, closed) lives in the hq Beads under `blu-chf`; this file mirrors status and never replaces them.

## Done before the Dec 7 plan

| Phase | Slice | Acceptance (observable) |
|-------|--------|-------------------------|
| **0** | Language + IR parser | `parse` / `parse_file` turns `.glu` Goal/Limits into `models.py` IR; pytest green |
| **1** | OpenAPI → Utilities + Limits + HTTP prove | `python -m gluless prove … --mock` prints stage PASSes and can reach `PROVEN=YES` on the Monitoring fixture |
| **2** | Pack + Formula + vertical `ServicesHealthy` | Pack importable; Formula `gluless-prove` `[steps.check]` runs the pack check; `ServicesHealthy` contract proves under mock; suite green |
| **2.1** | Canonical IR schema | `api/contract.schema.json` generated from `gluless/models.py`; `python -m gluless.schema --check` clean; `api/openapi.yaml` imports → IR → JSON → IR unchanged |

README curation (ship-accurate entry) is also done.

## Phases and gates (plan: "The Agent-Native Language", Dec 7 2026)

| Phase | Gate | Acceptance | Status |
|-------|------|------------|--------|
| **0** | G0 | IR v0.1 frozen as the public contract, evidence policy type, conformance suite v0.1 (SACT/DACT) green, `v0.1.0` tagged | Met: `v0.1.0` released (#15, #17) |
| **1** | G1 | Response validation, evidence policy evaluation, approval resume bound to the contract digest, budgets as Limits, goal language; vertical slice green against the pinned Gas City Supervisor API subset with an approval round-trip | Met (#15, #16, #18) |
| **2** | G2 | Production run in Factory via `pack/formulas/gluless-prove` | Repo side done (#24 and the prover PR): native pack, formula, check, supervisor contract. The live Factory run is the server agent handoff below |
| **3** | G3 | OpenAPI, MCP and A2A Utilities under one Limit set | Met: import (#23, #25) and execution (#27, #28); one Limit set decides across all three |
| **4** | G4 | A second runtime passes conformance v0.1 | Met (#33): the Go runtime (`sdk/go`) passes all 22 SACT and 26 DACT files unchanged, and its contract and approval digests are byte-identical to the Python runtime. It executes OpenAPI; MCP and A2A are refused before any call, as conformance allows |

Rules that hold across phases: the planner stays trivial; no new transport,
policy engine, scheduler or secrets system; reuse upstream before writing new.
Kill criterion: if MCP or A2A ship the same semantics before G3, move upstream.

Release flow: see [RELEASING.md](RELEASING.md).

## Beads

Filed in the hq store with `parent=blu-chf` metadata. This table maps each
bead to the work that delivered it; the bead store holds its state.

| Bead | Work | Owner | Gate | Delivered by |
|------|------|-------|------|--------------|
| hq-a2ps3 | Release flow | refinery | G0 | #17, then the `v0.1.0` stamp |
| hq-ja9f4 | MCP Utility importer | foundry | G3 | #23, #27 |
| hq-8gk6r | A2A Utility importer | foundry | G3 | #25, #28 |
| hq-5sfao | G2 Factory run via `gluless-prove` | refinery | G2 | #24, the prover PR, then the run below (blocked by hq-2fa9j) |
| hq-naiya | Protect `release/v0.1.x`, turn off auto-delete of head branches | devops | release flow | repo admin |

## G2 Factory run (server agent handoff)

This thread cannot reach the Factory host, so a server agent with access runs
it. Native Gas City only: no scripts, no host edits outside the deploy.

1. Import the pack in the Factory city through a repo MR and its CI deploy:
   `[imports.gluless] source = "https://github.com/blueflyio/gluless/tree/<tag>/pack"`,
   with `<tag>` the newest `v0.1.0-dev.N` on `release/v0.1.x` (or `v0.1.0` once stamped).
2. In the same deploy, install `gluless` (from `sdk/python` at that tag) for the
   `python3` found on `/usr/local/bin:/usr/bin:/bin`, the PATH the check lane gets.
3. Confirm the formula resolves: `gc formula show gluless-prove --json` lists the
   `gc.check_path` under the imported pack's `assets/scripts/checks/gluless-check`.
4. Sling it at the supervisor (read only, no action is ever proposed):

   ```bash
   gc sling <agent> gluless-prove --formula \
     --var contract=<pack>/assets/contracts/supervisor-healthy.glu \
     --var openapi=http://<supervisor>/openapi.json \
     --var base_url=http://<supervisor>
   ```

5. Read the outcome on the step's iteration bead:
   - check exit 0: `PROVEN=YES`, the supervisor reports `status == ok` with at least one city running. G2 is met; attach the check output to hq-5sfao and close it.
   - exit 1: the run completed and the goal or evidence failed. Fix the world, not the contract.
   - exit 75: infrastructure (supervisor or OpenAPI unreachable, `bd` unavailable). It does not spend an attempt; retry once the host is up.
   - exit 78: a missing input (base_url included) or `gluless` not importable for that `python3`. The step stays open; fix step 2.

Owner: refinery. Bead: hq-5sfao.

## After the fixed build order

- Offline proof check: `gluless verify` (Python) and `Verify` (Go) re-derive a
  run's verdict from its record and contract with no network; `prove --record`
  keeps the record and the bound IR. One canonical form now covers every
  digest, evidence included. Conformance gains the additive `verify/` family.
- Hash-chained run ledger: each evidence item's `provenance.prev` links to the
  one before it from a per-run genesis; `prove` prints `LEDGER_HEAD`, and
  `verify --head` detects any dropped, inserted, reordered or re-sealed
  evidence item or approval (approvals are ledger entries). Plan records and
  wall time are outside the chain.

- Authority surface: `gluless surface` renders, statically, every Utility with
  the decision the runtime will make (allow, approval, deny), the limit that
  decided it, effect class, cost, autonomous mutations and the worst effect
  among them, budget ceilings, Goals and required evidence. Lines or `--json`;
  deterministic for a given contract digest. Go `ComputeSurface` renders the
  same bytes; the Go test pins parity against the Python renderer on every SACT
  accept fixture. A conformance `surface/` family is the rest of #65.

- Composition by Reference: IR 0.2 composition documents reference shared
  Goals, Limits, Utilities and EvidenceRequirements by content digest
  (`<kind>://<name>@sha256:<hex>`) and resolve, fail-closed, into a frozen
  IR 0.1 contract before digesting. `gluless publish` writes a node into a
  content-addressed store; `gluless resolve` resolves a document. Go
  `ResolveComposition` resolves identically; conformance `compose/` (8 cases)
  is passed by both runtimes.

- Signing and UNPROVEN: a runtime identity (Ed25519 `did:key`, seed from
  `GLULESS_SIGNING_KEY_FILE`, `gluless keygen`) attests every snapshot and
  Result over (contract, run, ledger_head, status); `verify` checks
  `SIGNATURE` and `--signer` requires an identity. `unproven <selector>`
  Limits and `unproven <expr>` Goals are markers that refuse autonomous
  execution before I/O; surface and `verify` (`UNPROVEN`) report them.
- Authority diff: `gluless diff --before a.json --after b.json` renders the
  Contract Decision Record over the two authority surfaces (never over text):
  `WIDENS` changes first, then narrowing, budgets, Goals, evidence.
  `--fail-on-widening` is the CI gate. Go `Diff` renders the same bytes.
- NSS projection: `gluless render --contract c.json [--out c.glu] [--check]`
  emits canonical `.glu`; exact inside the grammar's subset (proven by
  digest on every pack contract), named losses outside it. Text is never
  read by the runtime, verifier or conformance suite.
- Goal-directed planning is the default in both runtimes. The Go runtime now
  builds the same menu, makes the same choice and writes the same plan
  records; 17 DACT cases pin the plan digests. `first` remains selectable.

## Later

- GitLab Goal: waits for a GitLab OpenAPI or MCP Utility surface to import; no shell or `glab` glue. Likely owner of that surface (investigate before assigning): `api-schema-registry` or `api_normalization`, not GluLess; `gitlab_components` is CI, not the surface.
- Planner: the interface, a deterministic `goal-directed` planner and an adapter for model planners are in (`gluless.planner`); `first` stays the default. Making `goal-directed` the default needs its own conformance cases and the Go port.
- IR v0.2 (runtime schema): only when a change needs it; composition 0.2 lives beside IR 0.1, not instead of it. The frozen v0.1 schema still names the removed YAML compiler in the Contract description; that text changes with the next IR version.

## Out of scope

- Forking or hacking Gas City
- Declaring GluLess as a Formula or a seventh primitive
- City-local `[[gluless]]` keys
- Manifesto / walkthrough / Scratch plans as product authority (this file + README only)

## Operator proof commands

```bash
python3 -m gluless prove \
  --contract pack/assets/contracts/services-healthy.glu \
  --openapi api/openapi.yaml \
  --mock

python3 -m gluless prove \
  --contract pack/assets/contracts/supervisor-healthy.glu \
  --openapi http://<supervisor>/openapi.json \
  --base-url http://<supervisor>

./pack/assets/scripts/checks/gluless-check
cd sdk/python && python3 -m pytest
```

Gas City attachment (after pack import): Formula `gluless-prove` check.exec — see [pack/README.md](../pack/README.md).

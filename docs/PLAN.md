# GluLess — Status & Plan

Product thesis (one place): [README.md](../README.md). This file is the phased plan only.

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
| **0** | G0 | IR v0.1 frozen as the public contract, evidence policy type, conformance suite v0.1 (SACT/DACT) green, `v0.1.0` tagged | Done on `release/v0.1.x` (#15, #17). Final `v0.1.0` is cut by the Stamp release button on `main` |
| **1** | G1 | Response validation, evidence policy evaluation, approval resume bound to the contract digest, budgets as Limits, goal language; vertical slice green against the pinned Gas City Supervisor API subset with an approval round-trip | Done on `release/v0.1.x` (#15, #16, #18) |
| 2 | G2 | Production run in Factory via `pack/formulas/gluless-prove` | Not started |
| 3 | G3 | OpenAPI, MCP and A2A Utilities under one Limit set | Not started |
| 4 | G4 | A second runtime passes conformance v0.1 | Not started |

Rules that hold across phases: the planner stays trivial; no new transport,
policy engine, scheduler or secrets system; reuse upstream before writing new.
Kill criterion: if MCP or A2A ship the same semantics before G3, move upstream.

Release flow: see [RELEASING.md](RELEASING.md).

## Beads to file under blu-chf

Not filed yet: this work ran where `bd` is not available, so the server agents
file these. Owner is refinery, with foundry on the importers.

| Bead | Owner | Gate | Delivered by |
|------|-------|------|--------------|
| Freeze IR v0.1.0 as the public contract | refinery | G0 | #15 |
| Evidence policy type in the IR | refinery | G0 | #15 |
| Conformance suite v0.1 (SACT and DACT) | refinery | G0 | #15 |
| Release flow and v0.1.0 tag | refinery | G0 | #17, then Stamp release |
| Response validation against transport.responses | refinery | G1 | #15 |
| Approval resume bound to the contract digest, persisted run state | refinery | G1 | #15 |
| Goal language and evidence policy evaluation | refinery | G1 | #15 |
| Budgets as Limits (calls, wall time, spend) | refinery | G1 | #16 |
| `x-gluless-cost` in the OpenAPI importer | foundry | G1 | #16 |
| G1 vertical slice against the Gas City Supervisor API | refinery | G1 | #18 |
| MCP Utility importer | foundry | G3 | not started |
| A2A Utility importer | foundry | G3 | not started |

## Later

- GitLab Goal: blocked until a GitLab OpenAPI (or MCP) Utility surface exists in-repo; no shell or `glab` glue.
- Planner beyond "first READ / first MUTATION" stays out until a gate needs it.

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

./pack/assets/scripts/checks/gluless-check
cd sdk/python && python3 -m pytest
```

Gas City attachment (after pack import): Formula `gluless-prove` check.exec — see [pack/README.md](../pack/README.md).

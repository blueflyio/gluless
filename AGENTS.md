# AGENTS.md

## Project

**GluLess** — executable acceptance contracts: **Goal · Limits · Utilities**.

Human entry: [README.md](README.md). Plan: [docs/PLAN.md](docs/PLAN.md). Index: [llms.txt](llms.txt).

Proven Done = `gluless prove` / pack check reaches `PROVEN=YES` with evidence. Chat is not proof.

## Layout

```text
sdk/python/gluless/   Runtime + parser + OpenAPI importer
sdk/python/tests/     pytest
sdk/go/gluless/       Second runtime (Go), held to conformance v0.1
api/openapi.yaml      Example OpenAPI (x-gluless-* annotations)
api/contract.schema.json  Canonical IR JSON Schema (GENERATED from models.py)
pack/                 Gas City pack + Formula gluless-prove
conformance/v0.1/     SACT/DACT suite every runtime must pass
docs/PLAN.md          Phased status (only plan doc)
docs/gluless-specification.md   Language / IR reference
docs/RELEASING.md     Feature -> release (dev tag) -> main (pre-release) -> Stamp release
```

## Rules

1. Read source before proposing architecture.
2. Prefer DELETE → CONFIGURE → COMPOSE → REUSE → EXTEND → CREATE.
3. Prefer named Utilities (`Monitoring.services.list`) over shell/filesystem glue.
4. Semantic changes: failing test first, then smallest fix, then suite green.
5. Update README / PLAN when ship status or blockers change. Work state lives in the hq Beads under `blu-chf`.
6. Report evidence (`GOAL=`, `UTILITY=`, `LIMITS_CHECKED=`, `RESULT=`, `EVIDENCE=`), not confidence.
7. Do not fork Gas City; do not add `[[gluless]]` to `city.toml`; GluLess is not a Formula.

## Decision rule

Favor fewer concepts, fewer dependencies, stronger interfaces, clearer authority, observable execution. GluLess should remove glue, not become another layer of it.

# GluLess Go runtime

The second implementation of GluLess IR v0.1, held to the same
language-neutral conformance suite as the Python reference runtime
([conformance/v0.1](../../conformance/v0.1/README.md)). Passing those files
unchanged is gate G4 in [docs/PLAN.md](../../docs/PLAN.md).

```bash
cd sdk/go && go test ./...
```

What it implements, with the same semantics and violation codes as
`sdk/python/gluless`:

- IR decoding with unknown keys refused, and the canonical digest. A
  contract reference (`<id>@sha256:<hex>`) and an approval digest are
  byte-identical across both runtimes, so an approval can cross them.
- Static validation (SACT): `schema`, `limit.unparseable`, `budget.conflict`,
  `limit.selector_unmatched`, `goal.unparseable`, `evidence.unparseable`,
  `utility.unresolved`, `utility.effect_type_mismatch`.
- Limits (last match wins, secure default), budgets as Limits, the goal
  language, the evidence policy, response validation against the declared
  `transport.responses` (JSON Schema 2020-12 by an upstream validator, no
  `$ref` ever fetched).
- Approval resume bound to the contract digest and the pending action
  digest, single use, from a `RunStore` whose stored form is the Python
  runtime's.
- The trivial planner: observe with the first read utility, propose the
  first mutation utility.

It executes the `openapi` family over HTTP. `mcp` and `a2a` Utilities are
authorized like any other and then refused before any call; the run ends
`failed`, which the suite allows for a runtime without that binding.

```go
c, violations := gluless.DecodeContract(doc)
rt := gluless.NewRuntime(c, "run-1")
res := rt.Execute(map[string]any{}, gluless.Options{ServerURL: base, Store: gluless.NewFileRunStore("")})
// res.Status == "waiting_for_approval": build an Approval from res.PendingApproval, then
// res, err = gluless.NewRuntime(c, "run-1").Resume(approval, opts)
```

# gluless pack

A Gas City pack that proves a GluLess contract inside a city. Layout follows
the pack spec (docs.gascity.com/reference/specs/pack-spec):

```text
pack/
  pack.toml
  formulas/gluless-prove.toml           Formula v2, one checked step
  assets/scripts/checks/gluless-check   check.exec entrypoint (python3)
  assets/contracts/services-healthy.glu default contract
  assets/contracts/supervisor-healthy.glu Gas City supervisor contract (G2)
  assets/prompts/prove.md               step description
```

Import it; do not add `[[gluless]]` to `city.toml`:

```toml
[imports.gluless]
source = "https://github.com/blueflyio/gluless/tree/v0.1.0/pack"
```

Run it:

```bash
gc formula show gluless-prove
gc sling <agent> gluless-prove --formula \
  --var contract=<path.glu> --var openapi=<openapi.yaml> --var base_url=<http://host/v0>
```

How the check gets its inputs: Gas City runs checks with a whitelisted
environment, so operator env vars do not reach it. The formula writes its vars
onto the step as `gluless.contract`, `gluless.openapi` and `gluless.base_url`
metadata; the check reads them from the bead it judges (`bd show $GC_BEAD_ID
--json`) and passes them to the prover as argv, never through a shell. Empty
contract and openapi mean the pack defaults; an empty base_url is a config
error (exit 78). The check never proves against the demo mock.

Exit status: `0` proven, `75` the API or bead store could not be reached (no
verdict, attempt not spent), `78` cannot run as configured (step stays open), anything else is "not yet". The check only reads.

Requirement on the host: the `python3` on the check lane's PATH
(`/usr/local/bin:/usr/bin:/bin`) must import `gluless`, either installed or from
the GluLess checkout the pack ships in.

CI proof: `.github/workflows/g2-gascity-pack.yml` builds `gc` at the pinned
commit, compiles the formula from the import in
`conformance/harness/gascity/validation-city`, and runs the resolved check in
the check lane's environment.

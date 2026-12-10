Prove a GluLess contract under its Limits.

The check that closes this step runs the GluLess prover on the contract named
by this bead's `gluless.contract` metadata, binding its Utilities from
`gluless.openapi` (a path, or a URL such as the API's own /openapi.json), calling
`gluless.base_url` with `gluless.inputs`. Empty contract and openapi use the pack
defaults; an empty base_url is a config error (exit 78), never the demo mock.

There is nothing to edit. Close this step; the check decides.

- Exit 0: the Goals hold on re-observed state with the required evidence.
- Exit 75: the API or the bead store could not be reached. No verdict; the
  attempt is not spent.
- Exit 78: the check cannot run as configured (missing input, or `gluless` not
  importable). The step stays open; no attempt is spent.
- Any other exit: the Goals do not hold, or the contract was refused.

The prover only reads. A contract whose Limits require approval or deny the
observation fails the check; it never mutates.

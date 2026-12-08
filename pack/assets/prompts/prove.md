Prove a GluLess contract under its Limits.

The check that closes this step runs the GluLess prover on the contract named
by this bead's `gluless.contract` metadata, binding its Utilities from
`gluless.openapi` (a path, or a URL such as the API's own /openapi.json), calling
`gluless.base_url` with `gluless.inputs`. Empty values use the pack
defaults: the services-healthy contract against an ephemeral all-healthy mock.

There is nothing to edit. Close this step; the check decides.

- Exit 0: the Goals hold on re-observed state with the required evidence.
- Exit 75: the API or the bead store could not be reached. No verdict; the
  attempt is not spent.
- Any other exit: the Goals do not hold, or the contract was refused.

The prover only reads. A contract whose Limits require approval or deny the
observation fails the check; it never mutates.

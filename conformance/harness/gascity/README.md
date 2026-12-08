# Gas City harness for the G1 vertical slice

`gluless_slice_test.go` is dropped into `internal/api/` of a gastownhall/gascity
checkout at the commit the OpenAPI subset is pinned to
(`02e058598391329b7927405351ff62af89c44feb`). It serves the real supervisor mux
and handlers over a real socket, backed by gascity's own in-memory test state
with one running session, and writes `"<host:port> <city> <session id>"` to the
file named by `GLULESS_SLICE_ADDR`.

`sdk/python/tests/test_gascity_slice.py` then runs a GluLess contract against it
when `GLULESS_GASCITY_SLICE` holds that line: one read, one denied kill that is
never sent, one kill that waits for an approval bound to the contract and action
digests, and completion proven on state re-observed after the kill, with every
response validated against the pinned upstream schema.

`.github/workflows/g1-gascity-slice.yml` runs the whole slice in CI. What it is
not: a live city with real agents. The handlers are upstream's; the backing
state is upstream's test fake.

## validation-city (G2 repo side)

`validation-city/` is a fixture city whose only content is an import of
`pack/`. `.github/workflows/g2-gascity-pack.yml` builds `gc` at the same pinned
commit, runs `gc formula show gluless-prove --json` there, and
`sdk/python/tests/test_gascity_pack.py` checks that the check path resolves to
the pack asset, that the formula vars land on the judged bead as metadata, and
that the resolved check proves (exit 0) and reports an unreachable API as exit
75 in the check lane's sandboxed environment.

# Releasing GluLess

Branch flow, enforced by `.github/workflows/release.yml` on the GitHub mirror:

1. Work lands on a feature branch and merges by pull request into `release/v0.1.x`.
   Each push there runs the verify gate, then tags `v<version>-dev.<run>`.
2. `release/v0.1.x` merges by pull request into `main`. Each push there runs the
   verify gate, then tags `v<version>-rc.<run>`, publishes a GitHub pre-release,
   and fast-forwards `release/v0.1.x` to `main` so the next pull request starts level.
3. To ship, run the **Stamp release** button (Actions, release, Run workflow, on `main`).
   It tags `v<version>` at `main` and publishes the final release.

`<version>` is `project.version` in `sdk/python/pyproject.toml` (kept equal to
`pack/pack.toml`); its major.minor must match the frozen IR version for the 0.1 line.
After a stamp, bump the patch before the next promotion: every tagging job refuses
a version whose final `v<version>` tag already exists. `<run>` is the workflow run number: it only
grows, and dev and rc tags share it, so it is not consecutive.

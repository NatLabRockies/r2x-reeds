---
title: Contributors
---

## Source checkout

Source installation is for contributors. Normal users should follow
[published installation](/r2x-reeds/getting-started/installation/).

```bash
git clone https://github.com/NatLabRockies/r2x-reeds.git && cd r2x-reeds
```

Install locked project dependencies from the repository root:

```bash
uv sync --locked --all-groups
```

Run the repository's hooks and focused checks:

```bash
uv run prek run --all-files --hook-stage pre-push
```

Run focused tests when investigating a failure:

```bash
uv run pytest -q -m "not slow" --maxfail=1 --disable-warnings
```

Check source typing separately when needed:

```bash
uv run ty check ./src/r2x_reeds/
```

For a docs-only change, run hooks against the changed files so unrelated runtime
files are not formatted. The full pre-push suite remains the final repository gate.
Use the configured commands rather than the older `just type` recipe's `mypy` invocation.

Run the [documentation console checks](https://github.com/NatLabRockies/r2x-reeds/blob/main/docs/README.md#execute-python-examples) when editing examples.
Build the Astro site with `npm ci` and `npm run build` from `docs/`.
API pages and member navigation are generated from source during prebuild. Preview the
production output to check links and Pagefind search. See
[docs/README.md](https://github.com/NatLabRockies/r2x-reeds/blob/main/docs/README.md).
Keep release notes in `CHANGELOG.md`, link to actual source revisions and avoid
manufacturing versioned site archives. Update examples when public contracts change.

## ReEDS input-format tests

`tests/fixtures/reeds_current/` provides small, independent input samples. Each
sample records its source run and ReEDS commit. When a format changes, update
only the affected current sample.

`tests/data/test_Pacific.zip` is a reduced, adapted fixture, not a ReEDS PR 335
solve. Its class-indexed reports retain the Pacific capacity rows and hourly
profiles. It includes operating inputs from `test_Upgrader`, class adjustments
calculated from plant characteristics and vintage years, and synthetic pumped
storage energy based on reported power and duration. Update the tutorial's
pinned archive revision and the hash in `tests/test_docs_examples.py` together.

The `reeds_version(commit=...)` marker records a sample's source commit. It
neither selects fixtures nor establishes compatibility with an entire ReEDS
revision. The `compat` marker identifies explicitly marked compatibility cases.
The marked named-index case is synthetic and has no recorded ReEDS version;
other existing historical tests are not yet marked.

Run the marked cases separately:

```bash
uv run pytest --no-cov -m "reeds_version(commit='71762d95')"
uv run pytest --no-cov -m compat
```

# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.3.0] - 2026-11-21

1.2.3 was prepared but never published. Its changes (configurable search radius and odds-to-solve,
and the `solve_field_aggressive` config fix, listed under [1.2.3] below) first ship in this release.

The verify step no longer depends on the host's default solver config. Through 1.2.x it did, so the
same inputs, solver release, indices and CPU limit gave different solutions on different hosts: on MDP
survey fields the image centre moved by up to 0.9″ (about a pixel) between two otherwise identical runs.

### Fixed

- **The verify step read solve-field's default config, not astroeasy's.** Every solve runs solve-field
  twice: the solve, then `solve-field --verify <wcs>` to verify the solution and re-tweak its SIP terms.
  Only the solve was given the generated `astrometry.cfg`. The verify step fell back to the solver's
  default config. Where that file listed the index files, the verify step re-tweaked the WCS. Anywhere
  else (a stock install, a source build, a container whose indices are mounted elsewhere) it failed with
  "You must list at least one index". The verify step now reads the generated config, and gets the same
  `--cpulimit` as the solve.
- **A failed verify step was ignored.** Neither runner checked its exit status, so the first-pass WCS
  was returned as if verified. A solve whose verify step fails now fails, and solve-field's output is
  logged.
- **A verify step that found nothing still counted, and the local runner never verified a caller's
  map.** solve-field exits 0 whether or not it confirms the map it is given; it writes nothing when it
  finds no solution, and when the map fails it goes on to solve the field blind. The files an earlier
  step left in the run directory therefore passed for the verify step's result: with astrometry.net
  0.99 and its own test index, a map nothing confirms came back unchanged as a success through the
  Docker runner. The local runner skipped the verify step for a map the caller supplied, because it
  looked for the `.match` file only a solve leaves. Now both runners run the step, the earlier solution
  is set aside first, and only the step's own outputs count. `SolveResult.verification` says what it
  found: `verified` (the field of the map it was given, re-tweaked), `replaced` (another field: the
  two maps more than 5% of the frame apart somewhere in its inner half), or nothing, in which case a
  fresh solve's first pass is returned as it was, labelled `unverified`, and a caller's map fails.
- **The verify step replaced the solution's reference-star list.** It rewrites `<base>.rdls` with the
  stars of whichever index it settles on, usually the deepest: hundreds of mostly faint stars instead of
  the solving index's few dozen. That file is what a solve returns as `matched_stars`, so a working
  verify step changed what a caller measured against, not only the WCS. The solve and the verify step now
  run separately, and the solve's list is kept. On MDP, a pipeline consuming the list recovered the
  correlated observations it had lost with the verify step on.

### Added

- **Pinned astrometry.net release** (`ASTROMETRY_NET_VERSION = "0.99"`). Python dependency pins cannot
  express a C program on the PATH, so astroeasy enforces it at run time. `test_install()` /
  `astroeasy test-install` fail on another release, and so does every solve, with the new
  `SolverVersionError`. The solver is asked once per process; a missing solver is still left to the
  solve to report. `ASTROEASY_ALLOW_UNPINNED_SOLVER=1` opts out, with a warning, for evaluating other
  releases. `read_solver_revision()` reports which release a host has, for run provenance.
- **`verify_solution`** (default `True`). Set `False` to skip the verify/re-tweak step and return the
  solve's own, unverified solution, so whether it runs is configuration rather than an accident of the
  host. Verifying an existing WCS always runs, on both runners.
- **`SolveResult.verification`** (`Verification`: `verified`, `replaced`, `unverified`, `not_run`;
  `None` when there is no solution). A replacement keeps the verify step's reference-star list, since
  the solve's belongs to another field; a verified solve keeps the solve's.

- **A real-solver check in CI and the release** (`.github/workflows/real-solver.yml`). It builds the
  pinned astrometry.net release from source and runs the suite against it with
  `ASTROEASY_REQUIRE_REAL_SOLVER=1`, under which a test whose solver or index is missing fails instead
  of skipping. It runs on every push and pull request, and a release cannot reach PyPI without it.
  `tests/test_real_solver.py` solves a synthetic field against an index built for the test, through
  both runners: a fresh solve is verified and lands within 0.05 px of the truth, the true map is
  verified, and a map a degree off is replaced, not verified. The negative control
  (`ASTROEASY_NEGATIVE_CONTROL_INDEX`, astrometry.net's own `solver/index-9918.fits`) runs there too.

### Changed

- **The Docker image builds astrometry.net 0.99** (`ARG ASTROMETRY_NET_REF=0.99`) instead of whatever
  the upstream default branch was at build time. A test holds the image's ref and
  `ASTROMETRY_NET_VERSION` equal. The pinned release changes only in a minor release, so
  `astroeasy~=1.3.0` fixes a dependant's solver.
- **Upgrade note.** A host whose default config listed the indices already got the verify step's
  re-tweak and sees no change. A host whose verify step was failing now gets the re-tweaked solutions,
  which differ by up to about a pixel. Hosts with any astrometry.net other than 0.99 must install 0.99
  (see the README) or opt out. To keep the previous behaviour of hosts whose verify step was
  failing, set `verify_solution: false`. A caller's map that nothing confirms now fails on both runners;
  the cascade's T3 tier then escalates to its blind T4 tier instead of accepting the map unchanged.

## [1.2.3] - 2026-08-14 (never published; ships in 1.3.0)

### Added

- **Configurable plate-solve search radius** — `AstrometryConfig.search_radius`
  (degrees, default `10.0`). When the image metadata carries a boresight,
  `solve_field` passes `--ra`/`--dec` with a radius that was previously
  hard-coded at 10 degrees. That is generous for a sensor whose pointing is
  known to better than a degree: the solver spends its `cpulimit` searching sky
  the frame cannot contain, and a frame that will not solve burns the whole
  budget before failing. The default preserves the previous behaviour exactly.
- **Configurable solve acceptance threshold** — `AstrometryConfig.odds_to_solve`
  (default `None`). When set, `--odds-to-solve` is passed to `solve-field`;
  `None` omits the flag and keeps solve-field's own default. Raising it rejects
  marginal solutions that a downstream refinement would otherwise have to detect
  and discard.

### Fixed

- **`solve_field_aggressive` silently dropped six configuration fields.** It
  varies `max_sources` across attempts and rebuilt `AstrometryConfig` by hand to
  do so, copying 7 of the dataclass's 13 fields; `indices_series`,
  `tweak_order`, `output_dir`, `release_index_page_cache`, `search_radius` and
  `odds_to_solve` were reset to their defaults on every attempt. Two of those
  change solving outright — a caller selecting the `5200` index series got
  `5200_LITE`, and one setting `tweak_order=1` got `2` — so the aggressive path
  could fail, or succeed differently, where a direct `solve_field` call with the
  same config would not, and nothing surfaced the substitution. It now uses
  `dataclasses.replace`, which varies the one field by construction and cannot
  go stale as fields are added. **Behaviour change:** callers of
  `solve_field_aggressive` that set any of those six now get their configured
  value, so results on that path may move.


## [1.2.2] - 2026-08-04

Release and development infrastructure only — no library code changed. Note
that 1.2.1 was tagged but never published to PyPI, so this release is the first
to ship the index page-cache fix described below.

### Fixed

- **Broken badge images on the PyPI project page.** The Tests and Coverage
  badges used repo-relative paths, which GitHub resolves but PyPI cannot: PyPI
  renders the README standalone, so both 404'd. They now use absolute URLs.
- **`make install-dev` installed only the `[dev]` extra**, omitting `[cascade]`.
  Without `scipy`/`pillow` four cascade tests failed rather than skipping, so a
  fresh checkout looked broken. It now installs `[catalog,cascade,dev]`.

### Added

- **Continuous integration** (`.github/workflows/ci.yml`) — lint, tests on
  Python 3.11 and 3.12, and a build check on every push and pull request to
  `main`/`dev`. The repository previously had no CI.
- **Automated PyPI publishing** (`.github/workflows/python-publish.yml`) via
  Trusted Publishing (OIDC), so no API token is stored. It triggers only when a
  GitHub Release is published — never on a merge, and never for draft or
  prerelease releases — and pauses for manual approval on the `pypi`
  environment before uploading. Before releasing, it verifies the release tag
  matches `pyproject.toml`, that the version is not already on PyPI, and that
  lint, the test suite, and `twine check` all pass. Setup and procedure are
  documented in `docs/RELEASING.md`.
- **`ASTROEASY_TEST_INDICES`** to point the test suite at astrometry.net index
  files outside the default `/stars/data/share/5000/5200-LITE`. `conftest.py`
  previously claimed this was configurable but hardcoded the path.
- **Contributor documentation** for index files, the automatic container mount,
  the Docker/local test split, and the `ASTROEASY_TETRA3_TESTS` opt-in.

### Changed

- Vendored tetra3 redistribution compliance was audited and recorded in
  `astroeasy/_vendor/README.md`. Apache-2.0 §4(a)–(d) are satisfied and the
  upstream attribution notices are retained; no packaging change was needed.

## [1.2.1] - 2026-07-27

### Fixed

- **Index page-cache growth during repeated solves.** `solve-field` memory-maps the
  index tiles it reads, and the kernel keeps those pages resident in the OS page cache
  after the subprocess exits. A long-lived process that solves many frames sweeping the
  sky accumulated resident index pages without bound (toward the full index size),
  presenting as a slow memory leak. After each solve the index files are now advised
  `POSIX_FADV_DONTNEED`, dropping the clean cached pages; the next solve re-faults only
  the tiles it needs. Only clean pages are dropped, so the behavior is lossless, and it is
  a no-op on platforms without `posix_fadvise` (e.g. macOS, Windows). Enabled by default;
  opt out per-config with `AstrometryConfig.release_index_page_cache = False`.

## [1.2.0] - 2026-06-18

### Added

- **Cascade fast-solver (`astroeasy.cascade`)** — an optional, catalog-native
  escalation solver for fixed cameras that solve many frames. It runs
  cheapest-first — T0 (refine from a prior/boresight) → T1 (tetra3 lost-in-space
  pattern match) → T3/T4 (the existing astrometry.net `solve_field` backstop) —
  and only returns a solution that clears a likelihood-based acceptance gate, so
  a confident-but-wrong match is rejected rather than returned. Entry point:
  `astroeasy.cascade.solve()`.
- **Offline Gaia mirror reader (`astroeasy.catalog.mirror`)** — query a local
  HEALPix-tiled binary star catalog with no network (`query_mirror_box`,
  `query_gaia_field_local`, `read_tile`).
- **New CLI commands** for the cascade workflow: `characterize` (measure a
  sensor from blind-solved frames and persist a profile + artifacts),
  `build-tetra3-db`, and `build-index`.
- **`[cascade]` install extra** (`pip install "astroeasy[cascade]"`) pulling
  `scipy` and `pillow` for the vendored tetra3 pattern matcher.
- `query_gaia_field()` gains an optional `mirror_dir=` argument to serve a query
  from a local mirror instead of the online TAP service.
- Vendored [tetra3](https://github.com/smroid/cedar-solve) (cedar-solve fork,
  Apache-2.0) under `astroeasy/_vendor/` so `[cascade]` is self-contained;
  provenance in `astroeasy/_vendor/README.md`.

### Fixed

- Removed an intermittently failing plotting test (`test_contrast_parameter`)
  that compared two stretches of unseeded random noise; it is now deterministic.
- Mirror tile reads now raise a clear error for a missing tile and warn on a
  truncated/non-record-aligned tile, instead of failing opaquely or silently
  dropping records.
- Sensor characterization no longer emits a (degenerate) rotation prior from
  fewer than three frames, and surfaces a tied parity vote instead of silently
  defaulting it.

### Backwards compatibility

**This release is fully backwards compatible.** The cascade is purely additive:
`astroeasy.__init__`, `solve_field`, the models, config, indices, and Docker/
local backends are unchanged, and the core dependency set is unchanged. Users
who use astroeasy for astrometry.net plate solving need nothing new — the
cascade and its heavy dependencies live behind the optional `[cascade]` extra
and the `astroeasy.cascade` namespace, imported lazily, so importing and using
the library without that extra installed works exactly as in 1.1.0.

## [1.1.0] - 2026-06-04

### Added

- FOV-filtered index downloads (`--fov`) to fetch only the index files needed
  for a camera's field of view, and a matching `examine --fov` validation.

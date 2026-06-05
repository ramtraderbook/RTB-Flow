# Delta for Fidelity

## ADDED Requirements

### Requirement: CI Fixture Data Provisioning

Fidelity gate tests MUST have access to a deterministic, versioned fixture dataset so that all active gates execute without local `data/`. Tests MUST prefer local full data when available and fall back to the committed fixture only when local data is absent. Fixture size and schema MUST be bounded and documented.

#### Scenario: Fixture provides data when local absent

- GIVEN a CI environment where `PROJECT_ROOT / "data"` does not exist
- WHEN a fidelity gate test resolves its data directory
- THEN the test MUST use `backend_nautilus/tests/fixtures/data/` as fallback and proceed without skips

#### Scenario: Local data preferred over fixture

- GIVEN a local environment where `PROJECT_ROOT / "data"` contains the required parquet files
- WHEN a fidelity gate test resolves its data directory
- THEN the test MUST use the local `data/` directory, not the fixture directory

#### Scenario: Gate fails on skip, not false-green

- GIVEN a fidelity gate runner executing with fixture data
- WHEN any gate test is skipped or produces zero trades due to missing data
- THEN the runner MUST report `GATE_FAIL`; skips MUST NOT produce GATE_PASS

#### Scenario: Fixture regeneration is reproducible

- GIVEN local `data/btcusdt/` with 2026-03-10 data
- WHEN `scripts/regenerate_ci_fixtures.py` is executed
- THEN fixture files under `backend_nautilus/tests/fixtures/data/btcusdt/` are reproduced byte-exact (parquet content, not file metadata) from local data

#### Scenario: Fixture size bounded

- GIVEN the committed fixture directory
- WHEN total fixture size is measured
- THEN it MUST NOT exceed 1 MB

#### Scenario: Fixture schema documented

- GIVEN the fixture directory
- THEN a `README.md` MUST document origin date (2026-03-10), row counts per file, schema columns, and the regeneration command

## MODIFIED Requirements

### Requirement: CI Fidelity Gate Enforcement

Active Phase 2 fidelity gates (`wall_clock`, `determinism`, and `signal_parity`) MUST be enforceable as local and CI blockers. Future gates (trade parity, cache parity, paper/replay parity, event sanity expansions) MUST be added to the same gate runner when their phases introduce them. A failing active gate MUST prevent promotion or merge. Gate tests that cannot find data MUST fail explicitly rather than skip silently; GATE_PASS MUST NOT be produced when any selected test is skipped or exits with no trades.

(Previously: Required gates to block on failure but did not address skip-on-missing-data producing false greens)

#### Scenario: Pre-push hook blocks on gate failure

- GIVEN a developer pushes code to a monitored branch
- WHEN any fidelity gate test (`wall_clock`, `determinism`, or `signal_parity`) fails locally
- THEN the pre-push hook MUST reject the push with a message listing the failed gate(s)

#### Scenario: CI workflow blocks PR on gate failure

- GIVEN a PR targeting the main branch
- WHEN CI runs fidelity gate tests and any gate fails
- THEN the PR MUST be blocked from merge and the CI report MUST list which gate(s) failed

#### Scenario: All gates pass allows merge

- GIVEN a PR targeting the main branch
- WHEN all fidelity gate tests pass in CI
- THEN CI reports green and the PR MAY proceed to merge

#### Scenario: Skipped test produces GATE_FAIL

- GIVEN a CI run where a fidelity gate test cannot locate its data directory (neither local `data/` nor fixture)
- WHEN the test skips or exits with zero trades
- THEN the gate runner MUST report `GATE_FAIL` for that gate, not `GATE_PASS`
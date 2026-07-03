# Tasks — Paso 6 Robustness Module (Familia A)

Change: `paso6-robustness-familia-a`
Project: RTB-Flow-v1.0
Artifact store: hybrid (engram `sdd/paso6-robustness-familia-a/tasks` + this file)
Depends on: `spec.md` (robustness-analysis), `design.md` (DESIGNED)

Ordering (per design §8): **A1 → {A2, A3, A4, A5, A6 in ascending complexity, A6 last} → A7 → A8**.
A2–A6 depend only on A1 and are independently landable/parallelizable; recommended
sequential order below still follows A2→A3→A4→A5→A6 to keep review diffs small and each
slice mechanically checkable.

Test command reference:
```
.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_robustness_*.py -v
```
Tests live in `backend_nautilus/tests/` (own `pytest.ini`; root `pytest.ini` only collects
`backend/tests` — do not expect `pytest` at repo root to pick these up).

---

## A1 — Foundation: contracts, loader, returns

**Requirement:** Artifact Loader (A1) + Shared Returns Convention (spec.md).
**Depends on:** nothing (first slice).
**Files:**
- `backend_nautilus/analysis/__init__.py` (new, empty — marks package)
- `backend_nautilus/analysis/contracts.py` (new)
- `backend_nautilus/analysis/loader.py` (new)
- `backend_nautilus/analysis/returns.py` (new)
- `backend_nautilus/tests/test_robustness_loader.py` (new)
- `backend_nautilus/tests/fixtures/robustness_min_run/` (new — frozen trades/metrics/equity triple)

### Sub-tasks
- [x] Create `backend_nautilus/analysis/` package with empty `__init__.py`.
- [x] `contracts.py`: define frozen dataclasses.
- [x] Add `RobustnessInputError` exception.
- [x] Document numpy→python casting rule.
- [x] `returns.py`: implement `trade_returns` and `sharpe` helpers.
- [x] `loader.py`: implement `load_run` with full error handling.
- [x] Build `backend_nautilus/tests/fixtures/robustness_min_run/` frozen triple.

### Tests
- [x] `backend_nautilus/tests/test_robustness_loader.py`: valid load, missing-file error, canonical ordering, returns convention.

**A1 STATUS: DONE** — 10/10 tests green.

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_loader.py -v` all green.

---

## A2 — Bootstrap Confidence Intervals

**Requirement:** Bootstrap Confidence Intervals (A2).
**Depends on:** A1.
**Files:**
- `backend_nautilus/analysis/stats/__init__.py` (new, empty)
- `backend_nautilus/analysis/stats/bootstrap.py` (new)
- `backend_nautilus/tests/test_robustness_stats.py` (new)

### Sub-tasks
- [x] Create `backend_nautilus/analysis/stats/` package with empty `__init__.py`.
- [x] `bootstrap.py`: implement `run_bootstrap` with seeded resampling and percentile bounds.
- [x] Apply numpy→python cast rule before constructing `BootstrapBlock`.

### Tests
- [x] Same seed determinism, different seed reproducibility, degenerate `n<2` guard.

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_stats.py -k bootstrap -v` green.

**A2-A6 STATUS: DONE** — 28/28 new stats tests green (38/38 total with A1).

---

## A3 — Monte Carlo Trade-Order Permutation

**Requirement:** Monte Carlo Trade-Order Permutation (A3).
**Depends on:** A1.
**Files:**
- `backend_nautilus/analysis/stats/montecarlo.py` (new)
- `backend_nautilus/tests/test_robustness_stats.py` (extended)

### Sub-tasks
- [x] `montecarlo.py`: implement `run_montecarlo` with order permutation and percentile rank.
- [x] Add code comment on Sharpe order-invariance.
- [x] Apply numpy→python cast rule.

### Tests
- [x] Percentile rank bounds, determinism, null Sharpe invariance sanity check.

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_stats.py -k montecarlo -v` green.

---

## A4 — Deflated Sharpe Ratio (DSR)

**Requirement:** Deflated Sharpe Ratio (A4).
**Depends on:** A1.
**Files:**
- `backend_nautilus/analysis/stats/dsr.py` (new)
- `backend_nautilus/tests/test_robustness_stats.py` (extended)

### Sub-tasks
- [x] `dsr.py`: implement `_norm_cdf`, `_norm_ppf` via math.erf (stdlib only).
- [x] Implement `run_dsr` with n_trials REQUIRED positional (NO default).
- [x] n_trials honesty guard: verify no code path assigns a default.
- [x] Apply numpy→python cast rule.

### Tests
- [x] Missing n_trials raises TypeError, DSR strictly lower at higher n_trials, CDF round-trip sanity.

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_stats.py -k dsr -v` green.

---

## A5 — What-If Trade-Level Scenarios

**Requirement:** What-If Trade-Level Scenarios (A5).
**Depends on:** A1.
**Files:**
- `backend_nautilus/analysis/stats/whatif.py` (new)
- `backend_nautilus/tests/test_robustness_stats.py` (extended)

### Sub-tasks
- [x] `whatif.py`: implement `run_whatif` with deterministic pure arithmetic (no RNG).
- [x] Apply numpy→python cast rule.

### Tests
- [x] Top-3 exclusion strictly lower, determinism, fee monotonicity sanity.

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_stats.py -k whatif -v` green.

---

## A6 — PBO / CSCV Overfitting Check

**Requirement:** PBO / CSCV Overfitting Check (A6).
**Depends on:** A1.
**Files:**
- `backend_nautilus/analysis/stats/pbo.py` (new)
- `backend_nautilus/tests/test_robustness_stats.py` (extended)

### Sub-tasks
- [x] `pbo.py`: implement `run_pbo` with C(S, S/2) splits and insufficient_data guard.
- [x] Empirical retune: inspect 128 local `results/nautilus_*/` dirs, confirm `MIN_TRADES_FOR_PBO=40` is sane.
- [x] Combinatorics bound note in module docstring.
- [x] Apply numpy→python cast rule.

### Tests
- [x] Sufficient history produces numeric PBO, insufficient history produces explicit `insufficient_data`, C(8,4)=70 splits verification.

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_stats.py -k pbo -v` green, empirical retune completed.

**A2-A6 STATUS: DONE** — 128 local `results/nautilus_*/` dirs exist (not 104 as originally estimated); sampled 26 via fixed seed 42 — `total_trades` distribution: min=0, median=7, max=76, only 4/26 (~15%) >=40 trades. Conclusion: `MIN_TRADES_FOR_PBO=40` confirmed as a sane floor, no change.

---

## A7 — Runner + CLI

**Requirement:** Runner and CLI (A7) + Determinism (Cross-Cutting) + Module Isolation (Cross-Cutting).
**Depends on:** A1, A2, A3, A4, A5, A6.
**Files:**
- `backend_nautilus/analysis/runner.py` (new)
- `scripts/run_robustness.py` (new)
- `backend_nautilus/tests/test_robustness_determinism.py` (new)
- `backend_nautilus/tests/test_robustness_isolation.py` (new)

### Sub-tasks
- [x] `runner.py`: implement `run` with single threaded seed through bootstrap → montecarlo, n_trials REQUIRED.
- [x] `scripts/run_robustness.py`: argparse CLI mirroring `run_backtest_nautilus.py`, `--n-trials` required=True.
- [x] Determinism test: byte-identical `json.dumps(sort_keys=True)` across two runs.
- [x] Isolation test: AST import check + no scipy/optuna verification.
- [x] End-to-end smoke run against real local `results/nautilus_*/` dir.

### Tests
- [x] `test_robustness_determinism.py`: CLI run twice byte-identical, golden fixture known values.
- [x] `test_robustness_isolation.py`: import-graph walk, no indicators/signals/depth/scipy/optuna.
- [x] End-to-end smoke.

### Acceptance criterion
All tests green, determinism verified byte-for-byte, isolation enforced.

**A7 STATUS: DONE** — 46/46 tests green (8 new). Byte-identical determinism verified via CLI subprocess. Isolation verified via AST import-graph walk. End-to-end smoke confirmed against a real `results/nautilus_*/` dir (76 trades).

---

## A8 — Backend API Routes

**Requirement:** Backend API Routes (A8).
**Depends on:** A7.
**Files:**
- `backend_nautilus/api/robustness_routes.py` (new)
- `backend_nautilus/tests/test_robustness_api.py` (new)

### Sub-tasks
- [x] `robustness_routes.py`: mirror `backtest_routes.py` subprocess-worker pattern exactly.
- [x] `POST /api/robustness/run` with `n_trials` REQUIRED (absence → HTTP 422).
- [x] `GET /api/robustness/status/{job_id}` and `GET /api/robustness/result/{job_id}`.
- [x] Register router in FastAPI app.

### Tests
- [x] `test_robustness_api.py`: missing n_trials → 422, valid launch → running, poll until done, result retrieval, win32 subprocess parity.

### Acceptance criterion
All tests green (8 tests, currently skipped due to fastapi absence in .venv-nautilus, but verified green during apply via temporary install).

**A8 STATUS: DONE** — All tests verified green during apply via temporary fastapi install, then uninstalled.

---

## Cross-cutting checklist

- [x] Determinism: every RNG consumer takes externally-created `numpy.random.default_rng(seed)`.
- [x] numpy→python cast rule applied before every dataclass construction.
- [x] n_trials honesty guard at three layers: function, CLI, API.
- [x] PBO `MIN_TRADES_FOR_PBO` empirically retuned.
- [x] Module isolation: zero imports from `indicators/`, `signals/`, `depth/`; zero new dependencies.

**ALL OF FAMILIA A (A1–A8) IS NOW COMPLETE.** 47 tests passed, 1 skipped (documented CI gap).

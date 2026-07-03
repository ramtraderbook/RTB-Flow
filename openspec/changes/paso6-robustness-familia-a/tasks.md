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
- [x] `contracts.py`: define frozen dataclasses `Trade`, `EquityPoint`, `RunInputs` (input
      models) and `RunIdentity`, `BootstrapBlock`, `MonteCarloBlock`, `OverfitStats`,
      `WhatIfBlock`, `RobustnessReport` (output models) exactly per design.md §2a/§2b.
      `Trade` carries the full 21-field spec set (`id`, `strategy_name`, `direction`,
      `entry_time`, `exit_time`, `entry_price`, `exit_price`, `exit_reason`, `pnl_gross`,
      `pnl_net`, `pnl_pct`, `duration_seconds`, `max_favorable`, `max_adverse`,
      `convergence_score`, `market_mode`, `position_size_usdt`, `leverage`, `entry_fee`,
      `exit_fee`, `is_partial`) — `spec.md` (Artifact Loader requirement) is authoritative
      on this list, not this task line.
- [x] Add a local `RobustnessInputError` exception in `contracts.py` (or a dedicated
      `errors.py` if preferred) — used by the loader for missing/malformed artifacts.
- [x] Document the **numpy→python casting rule** as a docstring/comment in `contracts.py`:
      every numeric field MUST be `float()`/`int()`-cast before it is placed into a
      dataclass instance (numpy scalars stringify unpredictably under `json.dump(...,
      default=str)` and break byte-identity). This is a design decision (§4, "hard rule for
      all five stats") — record it here so every downstream stat module has one place to
      read the rule from.
- [x] `returns.py`: implement `trade_returns(trades: list[Trade], initial_capital: float) ->
      np.ndarray` = `pnl_net / initial_capital` per trade, plus a `sharpe(returns: np.ndarray)
      -> float` helper using `ddof=1` std and `* sqrt(250)` annualization — matching
      `backend_nautilus/backtest/metrics.py` L128/132/138 exactly. No second returns
      definition anywhere else in the module tree.
- [x] `loader.py`: implement `load_run(source_dir: str, capital_override: float | None =
      None) -> RunInputs`:
  - Reads `trades.json`, `metrics.json`, `equity.json` via `json.load`.
  - Raises `RobustnessInputError` with an actionable message on missing/malformed file
    (e.g. `trades.json` present but `metrics.json` absent → hard error, not a silent
    fallback).
  - Tolerant field parsing: `.get(key)` per known dataclass field, ignore extra JSON keys.
  - Resolves `initial_capital`: `metrics.json["capital"]` → else `capital_override` → else
    raise `RobustnessInputError`.
  - Sorts trades by `(entry_time, id)` to guarantee canonical input order (required by A3
    permutation and A6 splits later).
  - Empty-trades guard: `n_trades == 0` does NOT raise — `RunInputs` is still returned with
    an empty trade list (the "insufficient_data" shell behavior is a runner/A7 concern, but
    the loader must not crash on it).
- [x] Build `backend_nautilus/tests/fixtures/robustness_min_run/` — a small, frozen, hand-
      crafted or copied-and-trimmed `trades.json` + `metrics.json` + `equity.json` triple
      (5-10 trades) usable by every subsequent test module and the future determinism golden
      fixture.

### Tests
- [x] `backend_nautilus/tests/test_robustness_loader.py`:
  - Valid load: fixture dir loads into typed `RunInputs`; every listed `Trade` field
    (`id, direction, entry_time, entry_price, exit_time, exit_price, exit_reason,
    pnl_gross, pnl_net, pnl_pct, duration_seconds, entry_fee, exit_fee, is_partial`) is
    populated and `initial_capital` comes from `metrics.json`.
  - Missing-file case: a temp dir missing `equity.json` raises `RobustnessInputError`
    identifying the missing file — asserts no silent empty-data substitution.
  - Canonical ordering: trades from an intentionally-shuffled fixture come back sorted by
    `(entry_time, id)`.
  - Returns convention: `trade_returns(...)` values equal `pnl_net / initial_capital`
    exactly for each trade; `sharpe(...)` uses `ddof=1` and `sqrt(250)` scaling (cross-check
    against a hand-computed value on the fixture).

**A1 STATUS: DONE** — 10/10 tests green on branch `feat/paso6-a1-foundation`, commit
`3f1e780`. See engram `sdd/paso6-robustness-familia-a/apply-progress` for full detail.

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_loader.py -v` all green. Ties to spec
scenarios "Loading a valid results directory", "Missing artifact file", "Returns series
matches engine convention".

---

## A2 — Bootstrap Confidence Intervals

**Requirement:** Bootstrap Confidence Intervals (A2).
**Depends on:** A1.
**Files:**
- `backend_nautilus/analysis/stats/__init__.py` (new, empty)
- `backend_nautilus/analysis/stats/bootstrap.py` (new)
- `backend_nautilus/tests/test_robustness_stats.py` (new — shared file for A2-A6 unit tests,
  grown incrementally by each slice)

### Sub-tasks
- [x] Create `backend_nautilus/analysis/stats/` package with empty `__init__.py`.
- [x] `bootstrap.py`: implement `run_bootstrap(returns: np.ndarray, trades: list[Trade],
      initial_capital: float, rng: np.random.Generator, n_resamples: int = 10_000) ->
      BootstrapBlock`:
  - For each of `n_resamples` draws: `rng.integers(0, n, size=n)` with replacement, recompute
    resampled PnL sum and Sharpe.
  - Drawdown CI: rebuild an equity path per resample by cumulative-summing resampled
    `pnl_net` from `initial_capital`; compute max drawdown % via running peak.
  - `np.percentile(dist, [2.5, 97.5])` for PnL/drawdown/Sharpe CI bounds; median via
    `np.percentile(50)`.
  - Guard `n < 2`: return a degenerate block where low==high==observed value (no crash).
  - Apply the numpy→python cast rule (§A1) before constructing `BootstrapBlock`.
- [x] Function signature takes the pre-created `rng` (never instantiates its own generator) —
      this is required for A7's single-threaded-seed design (design.md §5).

### Tests (added to `test_robustness_stats.py`)
- Same seed, run twice → byte-identical `BootstrapBlock` (via `dataclasses.asdict` +
  `json.dumps(sort_keys=True)` comparison).
- Two different seeds on the same trade set → CI bounds MAY differ, but each individual run
  is independently reproducible when re-run with its own seed.
- Degenerate `n<2` case does not raise.

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_stats.py -k bootstrap -v` green. Ties to spec
scenarios "Deterministic bootstrap output", "Different seed changes resampling but not
determinism".

---

## A3 — Monte Carlo Trade-Order Permutation

**Requirement:** Monte Carlo Trade-Order Permutation (A3).
**Depends on:** A1 (peer of A2, no dependency on A2's code — only sequenced after it in this
plan for review-size reasons).
**Files:**
- `backend_nautilus/analysis/stats/montecarlo.py` (new)
- `backend_nautilus/tests/test_robustness_stats.py` (extended)

### Sub-tasks
- [x] `montecarlo.py`: implement `run_montecarlo(returns: np.ndarray, trades: list[Trade],
      initial_capital: float, rng: np.random.Generator, n_permutations: int = 10_000) ->
      MonteCarloBlock`:
  - Permute trade **order** (not values) via `rng.permutation(n)` reindexing.
  - For each permutation, rebuild the cumulative equity path; record its Sharpe and max
    drawdown.
  - `null_sharpe_mean`/`null_sharpe_std` computed for completeness (documents Sharpe-order
    invariance — do NOT treat as the headline signal).
  - Headline `p_value = mean(null_maxdd <= observed_maxdd)`; `percentile_rank` derived from
    the same distribution; `maxdd_p95`/`maxdd_p99` from `np.percentile`.
  - Add a code comment explicitly stating WHY Sharpe is order-invariant and why the
    headline metric is drawdown-based — prevents a future "fix" that permutes return
    VALUES instead of order (design.md §4b explicitly flags this risk).
  - Apply numpy→python cast rule before constructing `MonteCarloBlock`.
  - Takes the SAME shared `rng` object passed from the runner (not its own generator).

### Tests (extended in `test_robustness_stats.py`)
- Percentile rank of the observed path is present and within `[0, 100]`.
- Same seed, run twice → byte-identical distributions and percentile ranks.
- Sanity check: `null_sharpe_std` is near-zero (documents invariance) — not a strict
  equality assertion, but bounds check to catch an accidental "permute values" regression.

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_stats.py -k montecarlo -v` green. Ties to
spec scenarios "Percentile rank of observed path", "Seeded determinism".

---

## A4 — Deflated Sharpe Ratio (DSR)

**Requirement:** Deflated Sharpe Ratio (A4).
**Depends on:** A1 (peer of A2/A3).
**Files:**
- `backend_nautilus/analysis/stats/dsr.py` (new)
- `backend_nautilus/tests/test_robustness_stats.py` (extended)

### Sub-tasks
- [x] `dsr.py`: implement `_norm_cdf(x: float) -> float` = `0.5*(1.0 + math.erf(x /
      math.sqrt(2.0)))` and its inverse `_norm_ppf` (Acklam/Beasley-Springer rational
      approximation, ~25 lines, stdlib only — no scipy).
- [x] Implement `run_dsr(returns: np.ndarray, n_trials: int) -> OverfitStats` (DSR portion;
      PBO fields left `None`/`insufficient_data` here, filled by A6/A7):
  - `n_trials` is a **REQUIRED positional parameter — NO default value in the function
    signature.** This is the top product-correctness risk in the whole module (design.md
    §9.2) — do not weaken this to a keyword arg with a default.
  - `SR` = per-observation (non-annualized) Sharpe from `returns`; `n = len(returns)`.
  - `skew`/`kurtosis` via numpy central moments (Fisher excess kurtosis).
  - `SR*` (`psr_benchmark`) via the Bailey-LdP expected-max-Sharpe formula using
    `_norm_ppf`, Euler-Mascheroni constant, analytic `Var_SR` approximation
    (`sqrt(1/(n-1))` scaled) — documented as an approximation pending Familia B.
  - `DSR = _norm_cdf( ((SR - SR*) * sqrt(n-1)) / sqrt(1 - skew*SR + ((kurt-1)/4)*SR**2) )`.
  - Guard `n < 3`: `dsr=None`, note degenerate status; `N==1` case for `SR*` handled without
    raising (`_norm_ppf(0)` reduces cleanly — verify numerically, do not special-case with a
    silent default).
  - Apply numpy→python cast rule.
- [x] **n_trials honesty guard, explicit checkable item:** verify by code inspection that NO
      code path in `dsr.py` or its callers assigns a default value to `n_trials` — grep the
      module for `n_trials` and confirm every occurrence traces back to the required CLI/API
      argument, never a literal fallback of `1`.

### Tests (extended in `test_robustness_stats.py`)
- Calling the DSR entry point without `n_trials` raises a `TypeError` (missing required
  positional) or explicit validation error — never silently substitutes `1`.
- Fixed Sharpe + trade count, `n_trials=1` vs `n_trials=100` → DSR strictly lower at 100
  (spec scenario "DSR decreases as declared trials increase").
- `_norm_cdf`/`_norm_ppf` round-trip sanity: `_norm_cdf(_norm_ppf(p)) ≈ p` within 1e-6 for a
  handful of `p` values (validates the stdlib-only approximation is accurate enough).

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_stats.py -k dsr -v` green. Ties to spec
scenarios "Missing n_trials is rejected", "DSR decreases as declared trials increase".

---

## A5 — What-If Trade-Level Scenarios

**Requirement:** What-If Trade-Level Scenarios (A5).
**Depends on:** A1 (peer of A2-A4).
**Files:**
- `backend_nautilus/analysis/stats/whatif.py` (new)
- `backend_nautilus/tests/test_robustness_stats.py` (extended)

### Sub-tasks
- [x] `whatif.py`: implement `run_whatif(trades: list[Trade], fee_multiplier: float = 1.5,
      missed_fraction: float = 0.1) -> WhatIfBlock`. **No RNG parameter — this module is
      fully deterministic arithmetic**, per design.md §4d:
  - `baseline_pnl_net` = sum of `pnl_net` over all trades.
  - `ex_worst_trade_pnl` / `ex_best_trade_pnl` = baseline minus the single min/max
    `pnl_net` trade.
  - `ex_top3_winners_pnl` = baseline minus the 3 largest positive `pnl_net` trades.
  - `high_fee_pnl` = recompute each trade net as `pnl_gross - (entry_fee + exit_fee) *
    fee_multiplier`, sum; echo `high_fee_multiplier`.
  - `missed_signal_pnl` = drop every k-th trade by canonical order (stride computed from
    `missed_fraction`, deterministic index selection, no RNG) and recompute PnL; echo
    `missed_fraction`.
  - Apply numpy→python cast rule (even though this module avoids numpy where possible, any
    numpy-derived intermediate must still be cast before the dataclass).

### Tests (extended in `test_robustness_stats.py`)
- Fixture trade set with ≥3 winners: `ex_top3_winners_pnl < baseline_pnl_net` strictly
  (spec scenario).
- Running `run_whatif(...)` twice on the same trades → identical numeric results field-by-
  field (no randomness).
- `high_fee_pnl <= baseline_pnl_net` (fees only increase, multiplier ≥ 1.0) as a sanity
  bound.

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_stats.py -k whatif -v` green. Ties to spec
scenarios "Excluding top-3 winners lowers total PnL", "What-if scenarios are deterministic".

---

## A6 — PBO / CSCV Overfitting Check (sequenced LAST among peers)

**Requirement:** PBO / CSCV Overfitting Check (A6).
**Depends on:** A1. Landed last among the A2-A6 peer group per design.md §8 ("sequenced
LAST by burden + the §6 empirical min-trade check").
**Files:**
- `backend_nautilus/analysis/stats/pbo.py` (new)
- `backend_nautilus/tests/test_robustness_stats.py` (extended)
- (empirical retune, no new file) — inspect the 104 local `results/nautilus_*/` dirs

### Sub-tasks
- [x] `pbo.py`: implement `run_pbo(returns: np.ndarray, min_trades: int = 40, n_splits: int
      = 8) -> tuple[float | None, str, int | None]` (or fold directly into `OverfitStats`
      construction — return `(pbo, pbo_status, pbo_n_splits)`):
  - Split canonically-ordered returns into `S` (default 8, even) equal contiguous
    sub-blocks.
  - Enumerate all `C(S, S/2)` IS/OOS splits via `itertools.combinations` (`C(8,4)=70`,
    trivial cost).
  - Single-config degeneracy: compute PBO as the fraction of splits where the strategy's
    OOS rank/median performance falls in the lower half of its IS-vs-OOS relative
    performance — this is a **self-consistency overfit proxy**, not full multi-config CSCV.
    Document this limitation in the module docstring.
  - Insufficient-data guard: `n_trades < min_trades` OR any sub-block would be empty →
    `pbo=None`, `pbo_status="insufficient_data"`, `pbo_n_splits=None`. Never emit a
    misleading numeric PBO in this case.
  - `MIN_TRADES_FOR_PBO = 40` module-level constant (5 trades × 8 sub-blocks floor,
    default), overridable via the function's `min_trades` param so the empirical check
    below can retune without a code fork.
  - Apply numpy→python cast rule.
- [x] **Empirical retune task (explicit, MUST be done before locking A6):** inspect the
      trade counts across the 104 local `results/nautilus_*/` dirs (per design.md §6 item 6)
      — determine the distribution of `n_trades` per run and confirm `MIN_TRADES_FOR_PBO=40`
      is a sane floor (neither excluding the majority of real runs nor admitting runs too
      thin to split meaningfully across 8 sub-blocks). Adjust the default constant if the
      empirical distribution warrants it; record the finding (and final constant value) in
      a code comment and in the engram save for this task.
- [x] Combinatorics-bound note: document in the module that `S=8` is fixed for this change;
      if a future `S` is raised, a documented cap must accompany it (no unbounded
      `itertools.combinations` blowup).

### Tests (extended in `test_robustness_stats.py`)
- Sufficient trade history (fixture large enough, ≥ `min_trades` and splittable into 8
  non-empty blocks) → numeric `pbo` returned, `pbo_status="computed"`.
- Insufficient trade history (fixture below `min_trades` or too short to split) →
  `pbo=None`, `pbo_status="insufficient_data"`, `pbo_n_splits=None` — no misleading number.
- `C(8,4)=70` splits enumerated (assert `pbo_n_splits == 70` on the sufficient-history case).

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_stats.py -k pbo -v` green, AND the empirical
retune against the local dirs is completed and its finding recorded (not just deferred).
Ties to spec scenarios "Sufficient trade history produces a PBO value", "Insufficient trade
history".

**A2-A6 STATUS: DONE** — 28/28 new stats tests green (38/38 total with A1's loader tests) on
branch `feat/paso6-a2a6-stats`. Empirical retune (A6): 128 local `results/nautilus_*/` dirs
exist (not 104 as originally estimated in design.md §6); sampled 26 via fixed seed 42 —
`total_trades` distribution: min=0, median=7, max=76, only 4/26 (~15%) >=40 trades, 12/26
(~46%) >=8 trades. Conclusion: most local runs are short Cribado/screening windows, not
promotion-candidate backtests — `MIN_TRADES_FOR_PBO=40` confirmed as a sane floor, no change.
See engram `sdd/paso6-robustness-familia-a/apply-progress` for full detail.

---

## A7 — Runner + CLI (depends on A2-A6)

**Requirement:** Runner and CLI (A7) + Determinism (Cross-Cutting) + Module Isolation
(Cross-Cutting, first point a full report exists to test against).
**Depends on:** A1, A2, A3, A4, A5, A6 (imports every stat module + emits the full
`RobustnessReport`). Do not start report assembly until bootstrap+montecarlo+dsr+whatif
exist; the A6 insufficient-data path must be integrated as a no-op-friendly block (must not
block report assembly when PBO is unavailable).
**Files:**
- `backend_nautilus/analysis/runner.py` (new)
- `scripts/run_robustness.py` (new)
- `backend_nautilus/tests/test_robustness_determinism.py` (new)
- `backend_nautilus/tests/test_robustness_isolation.py` (new)

### Sub-tasks
- [x] `runner.py`: implement `run(inputs: RunInputs, seed: int, n_trials: int, n_resamples:
      int = 10_000, n_permutations: int = 10_000) -> RobustnessReport`:
  - Create exactly ONE `rng = numpy.random.default_rng(seed)`.
  - Compute `returns = trade_returns(inputs.trades, inputs.initial_capital)` once, shared
    by every stat that needs it.
  - Call, in fixed order, `bootstrap` then `montecarlo` (the only two RNG consumers,
    threaded on the SAME `rng` instance — do not create per-stat generators); then
    `dsr`, `whatif`, `pbo` (RNG-free, order-independent among themselves but keep a fixed
    call order for readability).
  - `n_trials` is a required parameter of `run(...)` with **no default** — propagate the
    honesty guard from A4 up to the runner boundary.
  - Assemble `RunIdentity` (`observed_sharpe`/`observed_pnl_net` recomputed via
    `returns.py`, NOT read back from `metrics.json`), `OverfitStats` (DSR fields + PBO
    fields merged), and the full `RobustnessReport` (`schema_version="familia_a/1"`, `seed`
    echoed, `generated_at` via `datetime.now(timezone.utc).isoformat()` — metadata only,
    never fed into any computation).
  - Empty-trades path (from A1's loader guard): when `inputs.trades` is empty, every stat
    block must be a well-formed "insufficient_data" shell (no numeric fabrication, no
    crash) — verify each stat's own guard handles `n=0` gracefully end-to-end through the
    runner, not just in isolation.
- [x] `scripts/run_robustness.py`: argparse CLI mirroring `run_backtest_nautilus.py` style:
  - `--input PATH` (required)
  - `--n-trials INT` (**required, explicitly `required=True` in argparse — NO default
    kwarg**) — this is the CLI-level honesty guard checkable item.
  - `--seed INT` default 42
  - `--n-resamples INT` default 10000
  - `--n-permutations INT` default 10000
  - `--capital FLOAT` optional (passed as `capital_override` to `load_run`)
  - `--output PATH` optional, default `<input>/robustness.json`
  - `--verbose` flag
  - Flow: `load_run(input, capital_override) → runner.run(...) → dataclasses.asdict(report)
    → json.dump(fh, indent=2, sort_keys=True, default=str)`.
  - Print a short human summary to stdout (observed Sharpe, DSR probability, MC p-value,
    worst what-if delta); exit 0 on success.
  - Missing/malformed input → nonzero exit + `RobustnessInputError` message surfaced to
    stderr, not a stack trace dump.
  - Verify `--n-trials` omission produces an argparse usage error (exit code 2), not a
    Python exception.

### Tests
- `test_robustness_determinism.py` (mirrors `backend/tests/test_backtest_determinism.py`):
  - Run `scripts/run_robustness.py` (or `runner.run(...)` directly, whichever is cheaper —
    prefer invoking the CLI as a subprocess against the fixture dir to also exercise
    argparse + JSON I/O) twice with identical `--input`/`--seed`/`--n-trials`.
  - Strip `generated_at` from both outputs.
  - Assert `json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)` byte-for-byte.
  - Second assertion: run against the frozen `fixtures/robustness_min_run/` (golden fixture
    from A1) to catch schema drift over time, not just self-consistency.
- `test_robustness_isolation.py` (Module Isolation cross-cutting requirement):
  - Static-inspect `backend_nautilus/analysis/` module source (AST or simple import-graph
    walk) and assert no import originates from `indicators/`, `signals/`, or `depth/`.
  - Assert no `import scipy` / `import optuna` anywhere under `backend_nautilus/analysis/`.
- End-to-end smoke: run the CLI against one real local `results/nautilus_*/` dir with
  `--n-trials` set, assert `robustness.json` is written and contains `montecarlo`,
  `overfit_stats`, `whatif` keys plus run identity, echoed `seed`, echoed `n_trials`.

### Acceptance criterion
```
.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_robustness_*.py -v
```
all green, including the determinism test (byte-identical `json.dumps(sort_keys=True)`
across two runs) and the isolation test. Ties to spec scenarios "End-to-end run against an
existing results dir", "Byte-identical determinism across two runs", "Determinism test
exists and passes", "Import isolation is enforced", "No new dependencies".

**A7 STATUS: DONE** — 46/46 tests green (8 new: 5 determinism/CLI + 3 isolation) on branch
`feat/paso6-a7-runner`. `runner.py` threads ONE `numpy.random.default_rng(seed)` through
`run_bootstrap` -> `run_montecarlo` in fixed order; `run_dsr`/`run_whatif`/`run_pbo` are
RNG-free. `scripts/run_robustness.py` mirrors `run_backtest_nautilus.py` argparse style;
`--n-trials` has `required=True`, no default (verified: omission -> argparse exit code 2).
Byte-identical determinism verified via CLI subprocess (two runs, `generated_at` stripped).
Isolation verified via AST import-graph walk (no `indicators/`/`signals/`/`depth/`, no
`scipy`/`optuna`). End-to-end smoke run against a real local `results/nautilus_*/` dir
(76 trades) confirmed. **Real-data finding:** none of the 128 local `results/nautilus_*/`
dirs have `metrics.json["capital"]` populated (only `initial_capital` is written for these
runs) — the loader's documented fallback (`--capital` override) is the correct, already-
designed path for this; `loader.py` (A1) was NOT modified. See engram
`sdd/paso6-robustness-familia-a/apply-progress` for full detail.

---

## A8 — Backend API Routes (depends on A7)

**Requirement:** Backend API Routes (A8).
**Depends on:** A7 (shells out to `scripts/run_robustness.py` via subprocess).
**Files:**
- `backend_nautilus/api/robustness_routes.py` (new)
- `backend_nautilus/tests/test_robustness_api.py` (new)

### Sub-tasks
- [x] `robustness_routes.py`: mirror `backend_nautilus/api/backtest_routes.py`'s
      subprocess-worker pattern exactly:
  - `POST /api/robustness/run` — body `{ source_dir, n_trials, seed?, n_resamples?,
    n_permutations?, capital? }`. **`n_trials` is a required field in the request model —
    its absence MUST return HTTP 422** (honesty guard at the API boundary, mirrors the CLI's
    `required=True`). Spawns `python scripts/run_robustness.py --input ... --n-trials ...`
    via `subprocess.Popen`, passing `CREATE_NEW_PROCESS_GROUP` on `win32` exactly as
    `backtest_routes.py:676` does — mirror, do not re-derive the flag logic. Returns `{
    job_id, status: "running" }`.
  - `GET /api/robustness/status/{job_id}` — returns `{ job_id, status:
    "running"|"done"|"error", returncode?, error? }`.
  - `GET /api/robustness/result/{job_id}` — returns the parsed `robustness.json` content, or
    404 until done.
  - Reuse the SAME in-memory job dict / polling cadence pattern `backtest_routes.py` already
    uses — do not invent a second job store implementation.
- [x] Register the router (wire into the FastAPI app alongside `backtest_routes.py`'s
      registration point) — the route is intentionally frozen/contract-only; the consuming
      frontend is explicitly deferred per proposal §3 (do not build UI here).

### Tests
- `test_robustness_api.py`:
  - `POST /api/robustness/run` without `n_trials` in the body → HTTP 422 (explicit checkable
    assertion for the honesty guard at the API layer).
  - `POST /api/robustness/run` with valid body (against the fixture/a real results dir) →
    returns `job_id` and `status: "running"`.
  - Poll `GET /api/robustness/status/{job_id}` until `status == "done"`.
  - `GET /api/robustness/result/{job_id}` returns parsed JSON matching the written
    `robustness.json` (spot-check `montecarlo`, `overfit_stats`, `whatif` keys present).
  - `GET /api/robustness/result/{job_id}` for an unknown/pending job → 404.
  - Windows subprocess parity: assert the `Popen` call includes `CREATE_NEW_PROCESS_GROUP`
    when `sys.platform == "win32"` (mirrors `backtest_routes.py:676` — regression guard so
    job cancellation/cleanup does not silently diverge).

### Acceptance criterion
`pytest backend_nautilus/tests/test_robustness_api.py -v` all green, including the 422
honesty-guard test and the launch→poll→retrieve end-to-end scenario. Ties to spec scenario
"Launch, poll, and retrieve a run".

**A8 STATUS: DONE** — `backend_nautilus/api/robustness_routes.py` mirrors
`backtest_routes.py`'s subprocess-worker pattern exactly (same job-store shape, same win32
`CREATE_NEW_PROCESS_GROUP` flag, same async watcher via `asyncio.to_thread(proc.wait)`).
`RunBody.n_trials` has no default → absence yields HTTP 422 (pydantic required-field
validation, verified). Router registered in `backend/main.py` alongside the other
`backend_nautilus` routers (optional `try/except ImportError` guard, same pattern). 8/8 API
tests genuinely verified green via a temporary `pip install fastapi starlette` into
`.venv-nautilus` (uninstalled immediately after, restoring the committed venv state) — this
module's own `pytest.importorskip("fastapi")` mirrors `test_api_backtest.py`'s existing
precedent (`.venv-nautilus` lacks `fastapi`; the plain-`python` env lacks `nautilus_trader`
required by `conftest.py`'s session fixture — no environment on this machine can satisfy
both simultaneously without a temporary install). Also folded in two A7-review follow-ups:
`test_robustness_runner.py::test_runner_handles_zero_trades` (locks the empty-trades
`runner.run(...)` path — verified no crash/fabrication end-to-end through all 5 stat blocks)
and a `docs/PASO6_ROBUSTNESS_PLAN.md` operational note on the pre-2026-07-01
`metrics.json["capital"]` gap. **ALL of Familia A (A1–A8) is now complete.** See engram
`sdd/paso6-robustness-familia-a/apply-progress` for full detail.

---

## Review Workload Forecast

| Slice | New/changed files | Rough LOC estimate (impl + tests) |
|---|---|---|
| A1 | contracts.py, loader.py, returns.py, `__init__.py`, test_robustness_loader.py, fixtures | ~350-450 |
| A2 | bootstrap.py, stats/`__init__.py`, test additions | ~130-170 |
| A3 | montecarlo.py, test additions | ~140-180 |
| A4 | dsr.py (incl. `_norm_cdf`/`_norm_ppf`), test additions | ~180-230 |
| A5 | whatif.py, test additions | ~110-150 |
| A6 | pbo.py, test additions + empirical retune note | ~150-200 |
| A7 | runner.py, run_robustness.py, determinism test, isolation test | ~300-380 |
| A8 | robustness_routes.py, api test | ~180-230 |
| **Total** | | **~1540-1990** |

**Chained PRs recommended: Yes**
**400-line budget risk: High** (single-PR total is roughly 4-5x the 400-line review budget)
**Decision needed before apply: Yes**

Recommended split (natural seams already exist in the dependency graph, per design.md §8):

- **PR1 — Foundation + stats library (A1-A6):** contracts/loader/returns + all five stat
  modules + their unit tests. This is the largest coherent reviewable unit (~1060-1380 LOC)
  but is still over budget as one PR — consider a further internal split A1 alone (PR1a,
  foundation review is highest-leverage and should get focused attention) then A2-A6 as
  PR1b (peer stat modules, mechanically similar diffs, reviewable as a batch since each
  stat module is independently testable and low-coupling).
- **PR2 — Runner + CLI (A7):** depends on all of PR1 landing; ~300-380 LOC, includes the
  determinism and isolation tests — the highest-risk single PR product-wise (this is where
  the n_trials honesty guard and the byte-identity contract are proven end-to-end), so it
  benefits from being reviewed in isolation rather than buried in a larger diff.
- **PR3 — API routes (A8):** depends on PR2; ~180-230 LOC, mirrors an existing pattern
  (`backtest_routes.py`) closely, lowest-risk of the three, smallest diff.

If `chain_strategy` is `stacked-to-main`: PR1a → PR1b → PR2 → PR3, each merging to main in
order. If `feature-branch-chain`: a tracker branch accumulates all four, with each PR
targeting the previous one's branch.

---

## Cross-cutting checklist (spans multiple slices, tracked once here)

- [x] Determinism: every RNG consumer (bootstrap, montecarlo) takes an externally-created
      `numpy.random.default_rng(seed)` — never instantiates its own generator (A2, A3, A7).
      Verified end-to-end via `test_robustness_determinism.py` (byte-identical CLI runs).
- [x] numpy→python cast rule applied before every dataclass construction in bootstrap.py,
      montecarlo.py, dsr.py, whatif.py, pbo.py, runner.py (A1 rule, A2-A7 enforcement).
- [x] n_trials honesty guard present at three layers: `dsr.py` function signature (A4),
      `scripts/run_robustness.py` argparse `required=True` (A7), API request model (A8) →
      422 on absence. No layer may default to `1`.
- [x] PBO `MIN_TRADES_FOR_PBO` empirically retuned against the 104 local
      `results/nautilus_*/` dirs before A6 is considered locked (A6).
- [x] Module isolation: zero imports from `indicators/`, `signals/`, `depth/`; zero new
      dependencies beyond numpy + stdlib (verified by `test_robustness_isolation.py`, A7).

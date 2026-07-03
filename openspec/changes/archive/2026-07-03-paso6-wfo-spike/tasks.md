# Tasks — Paso 6 Familia B: WFO Spike (3-fold, fixed params)

Change: `paso6-wfo-spike`
Project: RTB-Flow-v1.0
Artifact store: hybrid (engram `sdd/paso6-wfo-spike/tasks` + this file)
Depends on: `specs/wfo-spike/spec.md`, `design.md`

Ordering (design §9): **wfo/contracts.py → {B1 purged_folds, B3 report} (pure, parallel) → B2 fold_runner → B4 CLI**. B5 tests written alongside each unit.

Test command (nautilus venv — plain `python -m pytest` fails, missing nautilus_trader):
```
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_wfo_*.py -v
```

**CROSS-CUTTING — fidelity guards MUST be explicit `raise WfoError`, NEVER bare `assert`** (asserts are stripped under `python -O`; these guards are load-bearing). Applies to the purge/embargo invariant, the argv cache-flag guard, and the read-back guard.

---

## B0 — `wfo/contracts.py` (foundation, every module imports it)

**Files:** `backend_nautilus/analysis/wfo/__init__.py`, `backend_nautilus/analysis/wfo/contracts.py`

- [x] Create `backend_nautilus/analysis/wfo/` package with `__init__.py` exporting `FoldSpec, SegmentMetrics, FoldResult, WfoRunIdentity, WfoReport, WfoError, generate_folds, run_fold, build_report` and `SCHEMA_VERSION = "familia_b_wfo/1"`.
- [x] `contracts.py` (stdlib-only imports): frozen dataclasses per design §2 — `FoldSpec` (fold_id, is_from, is_to[purge-trimmed], oos_from, oos_to, purge_days, embargo_days, gap_days), `SegmentMetrics` (total_pnl_pct, total_pnl, total_trades, win_rate, sharpe_ratio, execution_mode, validation_status, source_dir), `FoldResult` (fold_id, is_metrics, oos_metrics, decay_pct, is_window, oos_window, gap_days), `WfoRunIdentity` (strategy, date_from, date_to, k_folds, is_days, oos_days, purge_days, embargo_days, anchored=False), `WfoReport` (schema_version, generated_at, run, decay_metric, folds, oos_profitable_count, median_decay_pct, verdict, dsr=None).
- [x] `WfoError(Exception)` — raised on fidelity-guard violation / fold-config error; never swallowed.
- [x] Document the `float()/int()` cast rule for any value entering a dataclass (byte-identity, mirrors Familia A `contracts.py:7-18`).
- [x] Isolation: imports ONLY stdlib. No import from indicators/signals/depth/backtest, no optuna.

**Acceptance:** package imports cleanly under `.venv-nautilus`; `dataclasses.asdict(WfoReport(...))` → `json.dumps(sort_keys=True, default=str)` round-trips.

---

## B1 — `wfo/purged_folds.py` (pure date math)

**Files:** `backend_nautilus/analysis/wfo/purged_folds.py`, `backend_nautilus/tests/test_wfo_folds.py`
**Depends on:** B0. **Pure — no I/O, no RNG.**

- [x] `generate_folds(date_from, date_to, *, k_folds, is_days, oos_days, purge_days, embargo_days) -> list[FoldSpec]` per design §3. `datetime.date` arithmetic (`date.fromisoformat` + `timedelta`), inclusive calendar days. Rolling: `fold_origin = date_from + k*oos_days`; `IS=[fold_origin, +is_days-1]`; `IS_purged.is_to = +is_days-1-purge_days`; `OOS=[fold_origin+is_days+embargo_days, +oos_days-1]`; `gap_days = purge_days+embargo_days+1`.
- [x] **Fidelity guard #3 (explicit raise, not assert):** for every fold, if NOT `is_to_purged + timedelta(embargo_days) < oos_from` → `raise WfoError(f"fold {k}: purge/embargo overlap...")`.
- [x] **Bounds check:** compute `required_span = (k_folds-1)*oos_days + is_days + embargo_days + oos_days`; if `date_from + required_span - 1 > date_to` → `raise WfoError` with the exact overflow (so the CLI can print it before any replay).
- [x] Deterministic: no `datetime.now()`, no RNG.

**Tests (`test_wfo_folds.py`):** determinism (twice → asdict byte-identical); hand-computed known case (from=2026-02-13, k=3, is=10, oos=5, purge=1, embargo=1 → assert every is_from/is_to/oos_from/oos_to); purge/embargo invariant + `gap_days==purge+embargo+1` on every fold; rolling stride (fold k+1 origin = fold k origin + oos_days); overflow raises WfoError; edge purge=0/embargo=0 still strict `is_to<oos_from`.
**Acceptance:** `pytest -k folds` green; boundaries deterministic + purge/embargo-correct.

---

## B3 — `wfo/report.py` (pure assembler + verdict)

**Files:** `backend_nautilus/analysis/wfo/report.py`, `backend_nautilus/tests/test_wfo_report.py`
**Depends on:** B0. **Pure.** (Built in parallel with B1.)

- [x] `build_report(fold_results, *, identity, decay_metric="total_pnl_pct") -> WfoReport` per design §5.
- [x] `decay_pct` per fold (§5.2): `is_v=getattr(is_metrics,decay_metric)`, `oos_v=getattr(oos_metrics,decay_metric)`; `(oos_v-is_v)/abs(is_v)` else `0.0` if `is_v==0` (documented, not error).
- [x] `oos_profitable_count = sum(1 for f if getattr(f.oos_metrics, decay_metric) > 0)`; `median_decay_pct = statistics.median(f.decay_pct...)`.
- [x] **Verdict (§5.3):** `PASS` if `oos_profitable_count>=2 AND median_decay_pct > -0.40`; `WARNING` if `oos_profitable_count>=1 AND median_decay_pct > -0.60`; else `FAIL`.
- [x] `dsr = None` ALWAYS, with the documented reason (no trials → no honest deflation; mirrors A4 n_trials rule). `decay_metric` echoed into report. `float()/int()` casts before dataclass.

**Tests (`test_wfo_report.py`):** decay_pct formula incl. `is_v==0→0.0`; verdict table (construct fold sets → PASS/WARNING/FAIL incl. the boundary oos>=2 & decay=-50% → WARNING); `dsr is None`; median + oos_profitable_count correct; JSON round-trip byte-identical.
**Acceptance:** `pytest -k report` green.

---

## B2 — `wfo/fold_runner.py` (subprocess orchestrator — the risky one)

**Files:** `backend_nautilus/analysis/wfo/fold_runner.py`, `backend_nautilus/tests/test_wfo_runner.py`
**Depends on:** B0, B1 (FoldSpec) + reused `backend_nautilus/analysis/loader.py::load_run`. **Side-effectful.**

- [x] `_build_replay_argv(python_exe, script_path, *, strategy, date_from, date_to, capital, leverage, slippage_pct, fees_pct, symbol, data_dir, strategies_dir, output_dir) -> list[str]` per design §4.1. Hard-codes `--execution-mode nautilus_trade_fill` and `--mode precise`. The cache flag is NOT a parameter — structurally cannot be injected. **Fidelity guard #1 (explicit raise):** if `"--use-nautilus-cache" in argv` OR `"nautilus_trade_fill" not in argv` → `raise WfoError` (belt-and-suspenders; not bare assert).
- [x] `run_fold(spec, *, strategy, capital, leverage, slippage_pct, fees_pct, symbol, data_dir, strategies_dir, out_root, seconds_per_day=161.0, timeout_safety=3.0, python_exe=sys.executable) -> FoldResult`: runs IS then OOS subprocess (mirror `_run_compat_baseline_for_parity`, run_backtest_nautilus.py:1031-1066). Output dirs `results/wfo_<run_id>/fold_<k>_<is|oos>/` (`os.makedirs(exist_ok=True)`).
- [x] Timeout scaling: `seg_days = (date(seg_to)-date(seg_from)).days + 1`; `timeout_s = seg_days * seconds_per_day * timeout_safety`. `subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s)`; `TimeoutExpired`/`returncode!=0` → `raise WfoError` with stderr tail.
- [x] Collect via `load_run(output_dir, capital_override=capital)` → `RunInputs.metrics` dict. **Fidelity guard #2 (explicit raise, hard-fail):** if `metrics.get("execution_mode") != "nautilus_trade_fill"` → `raise WfoError`; if `metrics.get("validation_status") != "VALIDATED"` → `raise WfoError`. NOT skippable by any flag.
- [x] Build `SegmentMetrics` with explicit `float()/int()` casts. Return `FoldResult` (decay_pct left for report layer).

**Tests (`test_wfo_runner.py`, MOCKED subprocess — no real replay):** `monkeypatch subprocess.run` with `fake_run` that (a) captures argv + asserts no `--use-nautilus-cache`, has `nautilus_trade_fill`, correct `--from/--to/--output`; (b) writes synthetic metrics.json/trades.json/equity.json into `--output`; (c) returns rc=0. Direct `_build_replay_argv` guard test. Guard #2: synthetic metrics with `execution_mode=compat_fixed_slippage` → WfoError; `validation_status=WARNING` → WfoError; both canonical → success + SegmentMetrics populated. Timeout scaling asserted. `returncode=1` → WfoError with stderr tail.
**Acceptance:** `pytest -k runner` green; all fidelity guards proven with mocks; zero real replays.

---

## B4 — `scripts/run_wfo_nautilus.py` (CLI + cost guard)

**Files:** `scripts/run_wfo_nautilus.py`
**Depends on:** B1, B2, B3.

- [x] Argparse mirroring `scripts/run_robustness.py` (path setup :34-42, `main(argv=None)->int` :126-155). Flags per design §6 table: `--strategy` (req), `--from`/`--to` (req), `--k-folds`(3), `--is-days`(10), `--oos-days`(5), `--purge-days`(1), `--embargo-days`(1), replay params forwarded (capital/leverage/slippage-pct/fees-pct/symbol/data-dir/strategies-dir), `--seconds-per-day`(161.0), `--output`(default `results/wfo_<run_id>/wfo.json`), `--dry-run`, `--yes/-y`, `--verbose/-v`. Window NOT hardcoded — `2026-02-13→2026-05-31` only in help text as OI-safe example.
- [x] Flow: parse → `generate_folds(...)` (raises WfoError on bad config BEFORE cost) → **cost guard**: print fold plan (per-fold IS/OOS/gap) + `est_wall_s = total_days * seconds_per_day`, print `~{h}h`.
- [x] `--dry-run` → print plan + estimate, `return 0`, launch nothing.
- [x] **Confirmation gate:** if not `--yes`: `input("Launch 2k replays (~Nh)? [y/N] ")`; abort `return 1` unless y/yes; EOF (non-interactive) → abort.
- [x] Loop `run_fold(...)` per fold; any `WfoError` → stderr + `return 1` (no partial verdict).
- [x] `build_report(...)` → write `wfo.json` (`json.dump(asdict, indent=2, sort_keys=True, default=str)`). ASCII-only summary to stdout (Windows cp1252), mirror `run_robustness.py::_print_summary`.

**Acceptance:** `run_wfo_nautilus.py --strategy X --from 2026-02-13 --to 2026-05-31 --k-folds 3 --dry-run` prints the 3-fold plan + wall-time estimate and launches nothing. (Real non-dry run = manual one-off.)

---

## B5 — e2e smoke (marked slow/manual)

**Files:** `backend_nautilus/tests/test_wfo_smoke.py` (or fold into test_wfo_runner.py)

- [x] Mocked end-to-end: full CLI path with `fake_run` → asserts a valid `wfo.json` (3 folds, verdict, dsr=null) in sub-second time. This is the CI-default e2e.
- [x] One `@pytest.mark.slow`/`manual` test (skipped in default scope): 1-fold, 1-IS-day/1-OOS-day REAL replay via CLI, asserts `wfo.json` with `execution_mode=nautilus_trade_fill` on both segments. NOT in default CI.
- [x] The full ~2h 3-fold real run is a **manual documented one-off** — its wall-cost + verdict recorded in engram when executed (not part of the change's automated tests).

**Acceptance:** full `pytest backend_nautilus/tests/test_wfo_*.py -v` green in seconds; no real replay in default CI; no regression in existing `backend_nautilus/tests` (loader/contracts).

---

## Review Workload Forecast

| Slice | Files | Rough LOC (impl+tests) |
|---|---|---|
| B0 contracts | wfo/__init__.py, wfo/contracts.py | ~120-160 |
| B1 purged_folds | purged_folds.py + test_wfo_folds.py | ~180-240 |
| B3 report | report.py + test_wfo_report.py | ~150-200 |
| B2 fold_runner | fold_runner.py + test_wfo_runner.py | ~250-320 |
| B4 CLI | run_wfo_nautilus.py | ~160-220 |
| B5 smoke | test_wfo_smoke.py | ~60-100 |
| **Total** | | **~920-1240** |

**Chained PRs recommended: Maybe** (borderline — ~920-1240 LOC vs 400 budget). Natural split: **PR-B1** (B0+B1+B3, pure core, ~450-600 LOC) → **PR-B2** (B2 fold_runner, the fidelity-critical orchestrator, ~250-320) → **PR-B3** (B4 CLI + B5 smoke, ~220-320). **400-line budget risk: Medium-High. Decision needed before apply: Yes** (delivery_strategy=ask-on-risk).

---

## Cross-cutting checklist
- [x] Fidelity guards use explicit `raise WfoError`, NEVER bare `assert` (stripped under `python -O`): purge/embargo invariant (B1), argv cache-flag guard (B2), read-back execution_mode/validation_status (B2).
- [x] `wfo/` imports only `backend_nautilus.analysis.{contracts,loader}` + stdlib; no optuna; no new deps; no import of `run_backtest_nautilus.py::main()` (subprocess only).
- [x] Determinism: fold math has no RNG/wall-clock; `generated_at` is the only non-deterministic field in wfo.json.
- [x] All tests via `.venv-nautilus`; mocked subprocess (no real replay) in default CI.

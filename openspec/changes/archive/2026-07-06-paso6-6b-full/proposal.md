# Proposal — Fase 6B FULL: Walk-Forward Optimization with Optuna parameter search

**Change:** `paso6-6b-full`
**Phase:** Propose (PRD)
**Builds on:** the completed WFO spike (`backend_nautilus/analysis/wfo/`, fixed-params, on master) and Familia A (`backend_nautilus/analysis/stats/{dsr.py, montecarlo.py}`).
**Artifact store:** hybrid (engram `sdd/paso6-6b-full/proposal` + this file).

---

## 1. Problem & product value

### The trading problem
Every YAML strategy has tunable knobs — condition thresholds, `min_required`, stop-loss / take-profit / trailing / hold-time. Picking those knobs by hand (or by a single full-window backtest) is how you fool yourself: you land on the numbers that happened to fit the past. Those numbers do NOT survive contact with the future, and in this project "the future" is paper → testnet → **real capital**. Promoting an overfit parameter set is the most expensive mistake the system can make.

The WFO spike already answers *"does a FIXED param set decay out-of-sample?"* by running fresh `nautilus_trade_fill` replays across purged/embargoed folds. What it does **not** do is **search** the parameter space — and, critically, it cannot report an **honest** Deflated Sharpe Ratio, because DSR's whole point is to penalize you for *how many configurations you tried*. In the spike, `dsr` is hardcoded `None` and there is no trial count.

### What 6B adds (the product value)
6B adds the **optimizer**. Per purged fold, an Optuna study searches the strategy's tunable YAML params on the **in-sample (IS)** window — each trial being one fresh, fidelity-preserving `nautilus_trade_fill` replay — picks the best-fitness params, and **validates them once on the untouched out-of-sample (OOS)** window. Because the optimizer *counts* how many configurations it actually completed, it closes the **DSR honesty loop**: the OOS returns are deflated by the **real** number of trials, so a config that only looks good because we tried 30 variants gets flagged, not promoted.

Outcome in one sentence: **6B produces, per strategy, a walk-forward report where each fold carries its best-found params, an OOS result on data the optimizer never saw, and a Deflated Sharpe computed from the true trial count — so we promote parameter sets that are robust, not lucky.**

---

## 2. Scope (the optimizer slices)

All work is additive inside `backend_nautilus/analysis/wfo/` plus `scripts/run_wfo_nautilus.py` and `requirements-nautilus.txt`. The spike's fold math (`purged_folds.py`), guarded subprocess seam (`fold_runner.py`), and JSON contracts (`contracts.py`) are **reused**, not rewritten.

1. **Install Optuna** — pin `optuna==4.9.0` in `requirements-nautilus.txt` (pulls alembic/colorlog/sqlalchemy, all pure-python; verified no conflict with the Nautilus venv, Python 3.14.3 / numpy 2.4.6).
2. **Search-space extractor** — a module that, given a loaded base strategy YAML, emits a hardcoded **allow-list** of tunable field-paths (numeric-condition `value`s, `optional_conditions.min_required`, and the `exit_config` numeric fields) each with sensible per-field bounds. Never touches indicator/module/operator/timeframe.
3. **Temp-YAML writer** — for each trial: deep-copy the base strategy dict, mutate only the allow-listed leaf fields with the trial's suggested values, `yaml.safe_dump` under the **same basename** into a **per-trial** temp dir, and hand `--strategies-dir <tmp>` to the existing runner. (The `--strategies-dir` forwarding already exists end-to-end; no new CLI wiring in `fold_runner`.)
4. **`wfo/optimizer.py`** — an Optuna TPE study per fold. The objective = one fresh IS replay through the spike's **guarded** `fold_runner` path, returning the chosen fitness metric parsed from `metrics.json`. Trial-prunes degenerate low-trade configs.
5. **Extend `contracts.py`** — add `params` (and candidate/trial bookkeeping) to `FoldResult`; replace the hardcoded `dsr: None` with a real `OverfitStats`/DSR field computed via Familia A `run_dsr(is_returns, n_trials=<completed trials>)`.
6. **Extend `report.py`** — surface best params per fold and the real DSR in the verdict; keep the report's `decay_metric` on `total_pnl_pct`.
7. **`run_wfo_nautilus.py --optimize` CLI** — `--optimize`, `--n-trials N`, `--fitness-metric`, `--min-trades`; a dry-run wall-time estimate that includes `trials × IS` cost plus a confirmation gate.
8. **MCPT** — reference Familia A's trade-level `montecarlo.py` explicitly labeled "**NOT** a Masters/Aronson p-value"; formally defer price-level MCPT (see §3).
9. **Tests** — extractor/writer determinism, temp-YAML round-trip, mocked Optuna study + mocked subprocess, per-trial fidelity guards, no-OOS-leakage. No real replays in CI.

---

## 3. Explicit non-goals

- **NO price-level / aggTrades-stream MCPT.** Permuting the price stream breaks microstructure (delta, absorption, DOM the 3.1/3.2 indicators read) → violates the **inviolable** backtest↔live fidelity rule and costs a full replay per permutation. 6B does **not** add any price-permutation code. It references Familia A's existing *trade-level* permutation and labels it as not equivalent to a classical MCPT p-value. Classical price-level MCPT is **deferred** until a microstructure-preserving permutation scheme exists (none is known today).
- **NO real replays in CI.** Every test mocks the Optuna study and the replay subprocess. The real optimization is a documented, deferred **multi-day manual one-off** (mirrors the spike's still-pending baseline run).
- **NO parallel trials.** Sequential execution only; parallelism noted as future work (Optuna supports it, but it multiplies the fidelity-guard surface and the venv/subprocess concurrency risk).
- **NO frontend.** JSON artifact only.
- **NO refactor of `run_backtest_nautilus.py::main()`.** It stays a subprocess invoked exactly as the spike invokes it (19 `sys.exit` paths untouched).
- **NO change to the spike's fold math or fidelity read-back.** Reuse as-is.

---

## 4. Fidelity guards (first-class requirements)

These are acceptance-blocking, not nice-to-haves. Any violation raises `WfoError` and aborts the run.

1. **Per-trial reuse of the guarded path.** Every trial replay goes through `fold_runner`'s existing guarded seam: argv never contains `--use-nautilus-cache`, always `nautilus_trade_fill`, and the read-back hard-fails if the trial's `metrics.json` reports `execution_mode != nautilus_trade_fill` or `validation_status != VALIDATED`. The optimizer must **not** open a looser parallel replay path.
2. **Temp-YAML round-trip guard.** After writing a trial variant, an overridden field must **load back as the intended value** through the real `strategy_loader`, not silently fall to a schema default. A mutation that doesn't survive load is a fidelity break (you'd be optimizing a param that never reached the engine).
3. **Trial-scoped stale-dir guard.** The spike's stale-metrics guard is insufficient here: trials within a fold share the same strategy name and date window, so results dirs can collide. Extend the guard to key on a **trial-id** so trial N can never read trial N−1's `metrics.json`.
4. **No OOS leakage.** Optimizer trials must only ever receive **IS** dates in their argv. Assert that no trial's date window overlaps the fold's OOS window (off-by-one here = the optimizer peeking at the validation set = statistical fidelity break).
5. **Honest trial count.** Only **successfully completed** trials count toward the `n_trials` fed to `run_dsr`. Pruned/errored trials do NOT inflate the multiple-testing correction (that would *understate* overfitting risk — the opposite of the point).

---

## 5. The cost reality

This is a heavy, deliberate one-off — the CLI must make that impossible to trigger by accident.

- Measured basis: `fixed_overhead(600s) + days × 161s` per fresh replay. IS(10d) ≈ 2210s, OOS(5d) ≈ 1405s.
- **10 trials × 3 folds ≈ ~20h. 30 trials × 3 folds ≈ 56h (~2.35 days). 30 trials × 6 folds ≈ 113h (~4.7 days).**
- The `--optimize` CLI MUST print a **trials-inclusive** wall-time estimate (`n_trials × IS_cost + OOS_cost`, per fold, summed) and require an explicit confirmation (or `--dry-run` to just print the plan).
- The real optimization run is a documented manual one-off, run outside CI, on a machine that can spend days. CI only exercises the mocked path.

---

## 6. Resolved open questions (decisions, not deferrals)

- **Search space** → hardcoded field-path **allow-list** in the extractor: all numeric-condition `value`s + `optional_conditions.min_required` + the `exit_config` numeric fields (`stop_loss.value`/`offset_pct`, `take_profit.value`, `take_profit_2.value`, `trailing.pct`/`activation_rr`/`offset_pct`, `tp1_close_pct`, `max_hold_seconds`). Indicator/module/operator/timeframe are **never** touched (causal-by-design). Per-field bounds are derived from sensible ranges (e.g. ±X% around the base value; `min_required ∈ [1, M]`; exit percentages in documented ranges). The **design phase nails the exact bounds**.
- **Failed/pruned trials** → only **successfully completed** trials count toward the DSR `n_trials`.
- **`min_trades`** → **both**: an Optuna trial-prune (skip degenerate zero/low-trade configs early) **and** a post-hoc note in the report.
- **Fitness metric** → default **Sharpe** (trade-level), configurable via `--fitness-metric`; MAY diverge from the report's `decay_metric` (which stays `total_pnl_pct`).

---

## 7. Success criteria (measurable)

1. `run_wfo_nautilus --optimize --strategy X --n-trials N` (Optuna mocked in tests) produces a `wfo.json` where **each fold** carries a best `params` set, an OOS result computed on IS-invisible dates, and a **real** `dsr` derived from the **completed** trial count.
2. Per-trial fidelity guards are proven by tests: no `--use-nautilus-cache` in any trial argv, `nautilus_trade_fill` read-back enforced, trial-id stale-dir isolation, no OOS date leakage into trial argv.
3. Temp-YAML round-trip is tested: an overridden allow-listed field loads back as the intended value through the real loader.
4. Extractor and temp-YAML writer are **deterministic** (same base + same suggested values → byte-identical variant).
5. Only completed trials feed `run_dsr`; pruned/errored trials are excluded (tested).
6. The CLI prints a trials-inclusive wall-time estimate and gates the real (non-mocked) run behind confirmation/`--dry-run`.

---

## 8. Dependencies & sequencing

- **Upstream (done):** WFO spike on master (`purged_folds.py`, `fold_runner.py` guarded seam + read-back, `report.py`, `contracts.py`, `run_wfo_nautilus.py`); Familia A `stats/dsr.py::run_dsr`, `stats/montecarlo.py`, `loader.load_run`.
- **This change:** additive; extends contracts/report, adds optimizer + extractor + writer + CLI flag + optuna pin.
- **Downstream (out of scope):** Fase 6C scenarios; parallel trials; price-level MCPT; frontend surfacing.

Next phases can run in parallel: **sdd-spec** (formal requirements/scenarios) and **sdd-design** (exact bounds, extractor allow-list, optimizer control flow, contract shape, mocked-test seams).

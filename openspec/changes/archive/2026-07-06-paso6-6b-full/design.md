# Design: Fase 6B FULL — WFO with Optuna parameter search

## Technical Approach

Additive optimizer layer inside `backend_nautilus/analysis/wfo/`. Per purged fold, an Optuna
TPE study searches a hardcoded allow-list of tunable YAML fields on the **IS** window (each trial =
one fresh `nautilus_trade_fill` replay through the spike's **existing guarded seam**), picks the
best-fitness params, validates them **once** on the untouched **OOS** window, and computes a
**real Deflated Sharpe** from the true completed-trial count. The spike's fold math
(`purged_folds.py`), guarded subprocess seam (`fold_runner.py`), and JSON contracts are **reused,
never rewritten**. The optimizer imports `fold_runner`'s guarded segment runner + `_build_replay_argv`;
it MUST NOT open a looser parallel replay path.

## Module Layout & Dependency Direction

```
search_space.py ─┐            (imports models/strategy_loader to read base)
yaml_variant.py ─┤           (stdlib + yaml only)
                 ▼
           optimizer.py ──► fold_runner.run_segment  (guarded: argv + subprocess + read-back)
                 │           ├► search_space.build_space / suggest
                 │           ├► yaml_variant.write_variant
                 │           └► loader.load_run → returns.trade_returns → stats.dsr.run_dsr
                 ▼
           contracts.py (extended)  ◄── report.py (extended)  ◄── run_wfo_nautilus.py --optimize
```
Dependencies point inward (contracts has no deps). No cycles: `optimizer` is the only new
side-effect module and it reuses `fold_runner`'s guards rather than duplicating argv/read-back.

## Architecture Decisions

| Decision | Choice | Rejected | Rationale |
|---|---|---|---|
| Param injection | Per-trial temp YAML + `--strategies-dir <tmp>` | env/CLI value override | Runner is YAML-file-only (`_find_strategy_file`); forwarding already wired end-to-end |
| Guarded reuse | Promote `_run_segment`→public `run_segment`; optimizer calls it | Optimizer builds own argv/read-back | Single fidelity source; impossible to inject cache flag |
| Optuna in tests | Run **real** Optuna (seeded); mock only `subprocess.run` | Mock the study object | Anti-drift: real `_build_replay_argv`+read-back+`load_run` execute every trial |
| DSR scope | Per-fold `overfit_stats.dsr`; top-level `WfoReport.dsr` = fold-min (spec-mandated field) | Rename to `min_dsr` / pool IS across folds | Rename breaks spec's `dsr` scenario; pooling mixes windows; honesty is per search |
| base==0 conditions | Skip (non-tunable this run) | Arbitrary absolute window | Can't scale zero by ±Δ deterministically |

## Search-space extractor (`search_space.py`)

Given the base **raw YAML dict**, emit a deterministic list of `ParamSpec(field_path, kind, low, high[, step])`,
**sorted by `field_path`** (reproducibility). Allow-list field paths + bounds:

| Field path | Kind | Bounds / heuristic |
|---|---|---|
| `required_conditions[i].value` (numeric only) | float | `base>0`→`[base*0.5, base*1.5]`; `base<0`→`[base*1.5, base*0.5]`; `base==0`→**skip** |
| `optional_conditions.conditions[i].value` (numeric) | float | same Δ=0.5 rule |
| `optional_conditions.min_required` | int | `[1, len(optional_conditions.conditions)]` |
| `stop_loss.value` | float | `[0.1, 5.0]` |
| `stop_loss.offset_pct` | float | `[0.0, 1.0]` |
| `take_profit.value` (rr) | float | `[0.5, 5.0]` |
| `take_profit_2.value` (rr) | float | `[0.5, 5.0]`, repaired to `>= take_profit.value` |
| `exit_config.trailing.pct` | float | `[0.05, 2.0]` |
| `exit_config.trailing.activation_rr` | float | `[0.5, 3.0]` |
| `exit_config.trailing.offset_pct` | float | `[0.0, 1.0]` |
| `exit_config.tp1_close_pct` | float | `[10.0, 100.0]` |
| `exit_config.max_hold_seconds` | int | `[300, 7200]` |

Numeric = `isinstance(base, (int,float)) and not isinstance(base, bool)`. **Skip** bool/string
conditions and any field absent from the base dict. `indicator/module/operator/timeframe` never
touched (causal-by-design). `suggest(trial, space)` → `{field_path: value}` via
`trial.suggest_float/int`; tp2 clamped `>= tp1` post-sample.

## Temp-YAML writer (`yaml_variant.py`)

`write_variant(base_dict, params, tmp_dir, strategy_basename) -> path`: `copy.deepcopy(base_dict)`;
for each `field_path` set the leaf via a `_set_by_path` that splits on `.` and parses `name[i]`
indices (handles `required_conditions[0].value`, `exit_config.trailing.pct`, …);
`yaml.safe_dump(sort_keys=True)` to `<tmp_dir>/<strategy_basename>.yaml` (**same basename** so
`--strategies-dir` resolves it). Deterministic: same base + same params → byte-identical file.
Round-trip guarantee is asserted by tests through the **real** `strategy_loader`.

## Optimizer (`optimizer.py`)

`optimize_fold(spec, *, base_dict, strategy, space, n_trials, fitness_metric, min_trades, seed, out_root, tmp_root, **replay_kwargs) -> FoldResult`:

1. `study = optuna.create_study(direction="maximize", sampler=TPESampler(seed=seed))`.
2. `objective(trial)` — explicit control-flow steps (order matters):
   1. `params = search_space.suggest(trial, space)`.
   2. `variant_dir = <tmp_root>/fold_<k>_trial_<t>` (unique per trial-id) → `write_variant(...)`.
   3. `out_dir = <out_root>/fold_<k>_trial_<t>_is`.
   4. **rmtree scope-check (named step, NOT prose, NOT a bare `assert`)**: resolve
      `resolved_run_root = os.path.realpath(out_root)` and `resolved_out_dir = os.path.realpath(out_dir)`;
      `if not resolved_out_dir.startswith(resolved_run_root + os.sep): raise WfoError("trial out_dir escapes run root")`.
      Only after this guard passes → `shutil.rmtree(out_dir, ignore_errors=True)` + `os.makedirs(out_dir)`
      (kills any stale `metrics.json`). `python -O` strips asserts, so this MUST be an explicit `raise`.
   5. **OOS-leakage runtime guard (named step)**: assert the trial's replay window
      `[spec.is_from, spec.is_to]` does not overlap `[spec.oos_from, spec.oos_to]` —
      `if not (date(is_to) < date(oos_from) or date(oos_to) < date(is_from)): raise WfoError("trial IS window overlaps fold OOS window")`.
      This is a runtime `raise`, not a reliance on the fact that trials only receive `spec.is_*` by code structure.
   6. `seg = fold_runner.run_segment(seg_from=spec.is_from, seg_to=spec.is_to, strategies_dir=variant_dir, output_dir=out_dir, ...)`.
   7. **Two mutually-exclusive outcomes — DO NOT conflate them:**
      - **`WfoError` from `run_segment`** (fidelity guard fired: stale metrics, `execution_mode != nautilus_trade_fill`,
        `validation_status != VALIDATED`, subprocess timeout/crash) → **DO NOT catch it inside the objective.**
        Per this module's invariant (`contracts.py::WfoError` docstring — "always aborts the whole run"), it MUST
        propagate out of `objective` → out of `study.optimize` → up to the CLI top-level, which prints it and
        returns 1, exactly as `run_fold`/`run_wfo_nautilus.py` treat `WfoError` today. A fidelity violation is
        NEVER swallowed as a pruned trial.
      - **`seg.total_trades < min_trades`** (a legitimate low-trade config, NOT a fidelity failure) →
        `raise optuna.TrialPruned`. Pruned trials are excluded from `n_completed` and never inflate DSR.
   8. On success: `trial.set_user_attr("params", params)` and `("source_dir", seg.source_dir)`;
      return fitness from `seg` (sharpe default; profit_factor/calmar from extended `SegmentMetrics`).
3. `study.optimize(objective, n_trials=n_trials)` — runs with **no** `catch=` for `WfoError`, so any fidelity
   `WfoError` aborts the entire optimization (and therefore the whole WFO run).
4. `n_completed = sum(t.state == COMPLETE for t in study.trials)`. Best = `study.best_trial`; `best_params = best_trial.user_attrs["params"]`.
5. Write best variant → **one** OOS replay via `run_segment` (`spec.oos_from/oos_to`, `<out_root>/fold_<k>_oos`).
6. DSR: `load_run(best IS source_dir)` → `trade_returns(trades, capital)` → `run_dsr(returns, n_trials=n_completed)` → `OverfitStats`.
7. Return `FoldResult(..., params=best_params, candidate_params=[t.user_attrs["params"] for COMPLETE trials], n_completed_trials=n_completed, overfit_stats=stats)`.

Only COMPLETE trials feed `run_dsr` — pruned/errored never inflate the multiple-testing correction. A fidelity
`WfoError` is never a pruned trial; it aborts. Seeded sampler = deterministic trial sequence.

## Per-trial fidelity + trial-id stale guard

Every trial goes through `run_segment` → same `_build_replay_argv` (no `--use-nautilus-cache`,
always `nautilus_trade_fill`) + same hard read-back (`execution_mode`/`validation_status`/strategy/date).
Any `WfoError` these guards raise **propagates and aborts the run** — it is never demoted to a pruned trial.
Collision defense = **unique per-trial output dir** `fold_<k>_trial_<t>_is` **+ pre-run rmtree** of that
dir + the existing strategy/date read-back check. Two explicit runtime `raise WfoError` guards precede the
replay (both `raise`, never bare `assert`, because `python -O` strips asserts):
1. **rmtree scope-check** — `os.path.realpath` both paths; `raise WfoError` unless
   `resolved_out_dir.startswith(resolved_run_root + os.sep)` before any `rmtree` runs (scoped strictly under
   `results/wfo_<run_id>/`).
2. **OOS-leakage guard** — `raise WfoError` if the trial's `[is_from, is_to]` window overlaps the fold's
   `[oos_from, oos_to]`, rather than relying purely on the fact that trials only receive `spec.is_*` by code
   structure.

## Extended contracts (`contracts.py`)

- `SegmentMetrics += profit_factor: float, calmar_ratio: float, max_drawdown_pct: float` (read from `metrics.json`; enables fitness selection). numpy→python cast rule preserved.
- `FoldResult += params: dict, candidate_params: list[dict], n_completed_trials: int, overfit_stats: OverfitStats | None`.
  `overfit_stats.dsr` holds the **per-fold** Deflated Sharpe (with `n_trials`/`psr_benchmark`) from
  `run_dsr(is_returns, n_trials=n_completed_trials)`; `None` on a fixed-param fold.
- `WfoReport`: **KEEP the existing `dsr` field** (do NOT rename it to `min_dsr` — the spec's "WfoReport Contract"
  and the `dsr stays null without --optimize` scenario mandate a top-level `dsr`). Widen its annotation from
  `dsr: None` to `dsr: float | None`, defined as:
  - **fixed-param (non-`--optimize`) runs** → `None` (backward-compatible with the shipped spike; satisfies the
    `dsr stays null without --optimize` scenario).
  - **`--optimize` runs** → the **aggregate DSR** = the **MIN of `overfit_stats.dsr` across folds** (the
    fold-minimum, i.e. the weakest fold gates the verdict). Documented as the fold-minimum in the field comment.

  Also add `fitness_metric: str` (default `"sharpe_ratio"`) and keep `decay_metric`. `OverfitStats` imported from
  Familia A `analysis.contracts` (frozen → `asdict` recurses). So the report carries BOTH: top-level
  `WfoReport.dsr` (null-or-fold-min, the spec-mandated field the verdict gate reads) AND per-fold
  `FoldResult.overfit_stats.dsr` (full detail). The spec is NOT amended; the design conforms to it.
- JSON: unchanged pipeline — `dataclasses.asdict(report)` + `json.dump(sort_keys=True, default=str)`.

## Report/verdict extension (`report.py`)

`build_report` gains `fitness_metric`, computes per-fold `decay_pct` as today, sets the top-level
`WfoReport.dsr` to the **fold-minimum** of `overfit_stats.dsr` across folds (or `None` when no fold
carries overfit stats — the fixed-param path), and folds that same `dsr` into the verdict:
**PASS** = existing rule (`oos_profitable_count>=2 and median_decay>-0.40`) **AND**
`report.dsr is not None and report.dsr > 0.6`; else **WARNING**/**FAIL** per existing thresholds
(DSR<=0.6 downgrades PASS→WARNING). The verdict gate reads `WfoReport.dsr` (the fold-min), never a
separate `min_dsr`. Output documents fitness-vs-decay divergence: `fitness_metric`
(default sharpe) drives the optimizer's IS choice, `decay_metric` (`total_pnl_pct`) drives the
robustness verdict — they may differ by design.

**JSON shape (`--optimize` run, abbreviated):**
```json
{
  "schema_version": "familia_b_wfo/1",
  "fitness_metric": "sharpe_ratio",
  "decay_metric": "total_pnl_pct",
  "dsr": 0.71,                      // top-level = MIN(overfit_stats.dsr) across folds; null when fixed-param
  "verdict": "PASS",
  "oos_profitable_count": 3,
  "folds": [
    {
      "fold_id": 0,
      "params": {"stop_loss.value": 1.8, "take_profit.value": 2.4},
      "n_completed_trials": 12,
      "overfit_stats": {"dsr": 0.71, "n_trials": 12, "psr_benchmark": 0.0},
      "decay_pct": -0.12
    }
  ]
}
```
For a fixed-param (non-`--optimize`) run the top-level `"dsr"` is `null` and `overfit_stats` is `null`
per fold — identical to the shipped spike.

## CLI `--optimize` (`run_wfo_nautilus.py`)

New flags: `--optimize`, `--n-trials N` (default 30), `--fitness-metric {sharpe,profit_factor,calmar}`
(default sharpe), `--min-trades M` (default 5), `--seed S` (default 42). When `--optimize`: route each
fold through `optimizer.optimize_fold` instead of `run_fold`. Dry-run estimate:
`sum_over_folds(n_trials*(overhead + is_days*spd) + (overhead + oos_days*spd))`; print trials-inclusive
wall-time and gate behind the existing `--yes`/`input()` confirmation (`--dry-run` prints plan only).
MCPT: reference Familia A `stats/montecarlo.py` in docs as trade-level, "NOT a Masters/Aronson
p-value"; no new permutation code.

## Testing Strategy

| Layer | What | Approach |
|---|---|---|
| Unit | `_build_replay_argv` | Call REAL fn; assert `nautilus_trade_fill` present, `--use-nautilus-cache` absent |
| Unit | extractor determinism | Same base → identical sorted `ParamSpec` list; skips bool/string/base==0 |
| Unit | writer round-trip | `write_variant` → real `strategy_loader.load_strategies`; overridden leaf == intended (not default) |
| Unit | writer determinism | Two writes → byte-identical file |
| Integration | optimizer (mocked subprocess) | Real seeded Optuna + `monkeypatch subprocess.run` writing synthetic trades/metrics/equity into the trial dir; assert per-trial argv fidelity, IS-only dates, no OOS leakage |
| Integration | honest trial count | Force some trials < min_trades → pruned; patch `run_dsr` to capture `n_trials`; assert == completed only |
| Integration | isolation | All output under `tmp_path`; assert `results/` untouched |

No real replays in CI. Optuna is **not** mocked (only the subprocess is) → guards can't drift from
the real path.

## Ordering & Deps for Tasks

1. Pin `optuna==4.9.0` (`requirements-nautilus.txt`). 2. Extend `contracts.py`. 3. `search_space.py`
+ tests. 4. `yaml_variant.py` + tests. 5. Promote `run_segment` public seam in `fold_runner.py`.
6. `optimizer.py` + mocked-subprocess tests. 7. Extend `report.py` (verdict+fitness). 8. CLI
`--optimize` + dry-run estimate + confirmation. 9. Docs/MCPT reference note.

## Risks / Fidelity Notes

- **Mock drift** (highest): mitigated by mocking only `subprocess.run`, keeping real argv/read-back/loader.
- **Trial-dir collision**: unique per-trial dir + realpath-scoped rmtree (`raise WfoError` on escape) + strategy/date read-back.
- **Fidelity WfoError swallowed as a pruned trial** (would hide a stale/compat/non-VALIDATED replay): objective does
  NOT catch `WfoError`; only `total_trades < min_trades` prunes. Fidelity `WfoError` bubbles to the CLI and aborts.
- **Temp-YAML silent-default**: round-trip test through real loader is acceptance-blocking.
- **OOS leakage**: explicit runtime `raise WfoError` if trial `[is_from,is_to]` overlaps fold `[oos_from,oos_to]` (not code-structure-only).
- **DSR honesty**: only COMPLETE trials → `n_trials`; `run_dsr` has no default (guarded). Verdict gate reads top-level `WfoReport.dsr` = fold-min.
- **tp2<tp1** invalid params: clamp post-sample.
- **Cost**: real run is a deferred multi-day manual one-off; CLI gates it behind estimate+confirmation.

## Migration / Rollout

No migration. Additive; non-`--optimize` path unchanged. Real optimization run deferred (manual).

## Open Questions

- [ ] Verdict copy wording for top-level `WfoReport.dsr` (fold-min) vs per-fold `overfit_stats.dsr` — confirm at tasks/apply.
- [ ] Default `--n-trials`/`--min-trades` values (30/5) — tune if the manual run reveals better defaults.

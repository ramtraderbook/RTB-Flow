# Tasks: paso6-6b-full (Fase 6B-full — WFO + Optuna)

Source of truth: `openspec/changes/paso6-6b-full/design.md` (corrected, gate-passed) +
`openspec/changes/paso6-6b-full/specs/wfo-spike/spec.md`. Builds on the merged WFO spike
(`backend_nautilus/analysis/wfo/` on master: `contracts.py`, `purged_folds.py`,
`fold_runner.py`, `report.py`, `scripts/run_wfo_nautilus.py`).

Ordering follows design.md "Ordering & Deps for Tasks" (§ at end of file). Each task lists
exact files, checkboxes, its own test(s), acceptance criteria, and dependencies. Do not start
a task before its listed dependency is checked off.

---

## Task 1 — Pin Optuna dependency

**Files:** `requirements-nautilus.txt`

- [x] Add `optuna==4.9.0` to `requirements-nautilus.txt` (pinned, no range).
- [x] Install into `.venv-nautilus`: `.venv-nautilus/Scripts/python.exe -m pip install -r requirements-nautilus.txt`.
- [x] Import smoke: `.venv-nautilus/Scripts/python.exe -c "import optuna; print(optuna.__version__)"` prints `4.9.0`.

**Test:** manual import smoke above (no pytest needed for this task).

**Acceptance:** `optuna==4.9.0` resolves and imports cleanly in `.venv-nautilus`; no other
dependency in the venv is broken (re-run `pytest backend_nautilus/tests/test_wfo_smoke.py` to
confirm the existing spike still imports/runs green).

**Depends on:** nothing (first task).

---

## Task 2 — Extend `contracts.py` (frozen dataclasses)

**Files:** `backend_nautilus/analysis/wfo/contracts.py`

- [x] `SegmentMetrics` += `profit_factor: float`, `calmar_ratio: float`, `max_drawdown_pct: float`
      (read from `metrics.json` in `fold_runner._run_segment`'s return — wire the read in Task 5,
      just add the fields here). Cast via `float(...)` per the module's numpy→python casting rule
      (docstring lines 12-16).
- [x] `FoldResult` += `params: dict`, `candidate_params: list[dict]`, `n_completed_trials: int`,
      `overfit_stats: OverfitStats | None` (default `None` via `field(default=None)` — dataclass
      is frozen but can still have defaults since new fields come after existing ones with no
      defaults... verify field ordering: since `FoldResult` has no defaulted fields today, adding
      defaulted fields at the end is safe).
- [x] Import `OverfitStats` from `backend_nautilus.analysis.contracts` (Familia A, frozen).
- [x] `WfoReport.dsr` type widened from `dsr: None` to `dsr: float | None` — **keep the field
      name `dsr`, do NOT rename to `min_dsr`**. Update the field's docstring/comment to say:
      "None for fixed-param (non-`--optimize`) runs; the fold-minimum of
      `FoldResult.overfit_stats.dsr` across folds when `--optimize` was used."
- [x] `WfoReport` += `fitness_metric: str = "sharpe_ratio"` (default, so pre-6B call sites that
      don't pass it still work) — keep `decay_metric` unchanged.
- [x] Update the module docstring proof lines that reference "dsr always null" (lines 1-17) to
      reflect the new dual-purpose field.

**Test:** `backend_nautilus/tests/test_wfo_contracts.py` (new file):
- `FoldResult(...)` constructs with `params={}`, `candidate_params=[]`, `n_completed_trials=0`,
  `overfit_stats=None` when omitted (defaults work).
- `WfoReport(..., dsr=None)` still constructs (fixed-param shape) — `dsr=None` is valid.
- `WfoReport(..., dsr=0.71)` constructs (optimize shape) — `dsr` accepts `float`.
- `dataclasses.asdict(report)` round-trips through `json.dumps(..., default=str)` without error
  for both a `dsr=None` and a `dsr=0.71` instance.

**Acceptance:** `test_wfo_contracts.py` passes; `test_wfo_report.py` (existing, unmodified)
still passes unchanged (frozen dataclass widening is backward-compatible when defaults are
additive-only, field order preserved).

**Depends on:** Task 1 (Optuna installed, so `OverfitStats` import chain sanity-checks against
the real Familia A module — no functional dependency on Optuna itself here, but keeps ordering
per design).

---

## Task 3 — `search_space.py` (extractor)

**Files:** `backend_nautilus/analysis/wfo/search_space.py` (new), plus a `ParamSpec` dataclass
(define locally in this file — pure stdlib, no new contracts.py coupling needed since it's not
part of the JSON report shape).

- [x] `ParamSpec(field_path: str, kind: Literal["float","int"], low: float, high: float, step: float | None = None)`
      dataclass (frozen, stdlib only).
- [x] `build_space(strategy_dict: dict) -> list[ParamSpec]`: hardcoded allow-list per design's
      bounds table:
  - `required_conditions[i].value` (numeric only): `base>0 → [base*0.5, base*1.5]`;
    `base<0 → [base*1.5, base*0.5]`; `base==0` → **skip**.
  - `optional_conditions.conditions[i].value` (numeric): same Δ=0.5 rule.
  - `optional_conditions.min_required`: int, `[1, len(optional_conditions.conditions)]`.
  - `exit_config.stop_loss.value`: float `[0.1, 5.0]`.
  - `exit_config.stop_loss.offset_pct`: float `[0.0, 1.0]`.
  - `exit_config.take_profit.value`: float `[0.5, 5.0]`.
  - `exit_config.take_profit_2.value`: float `[0.5, 5.0]` (repaired `>= take_profit.value`
    post-sample — implemented in `suggest()`, not here).
  - `exit_config.trailing.pct`: float `[0.05, 2.0]`.
  - `exit_config.trailing.activation_rr`: float `[0.5, 3.0]`.
  - `exit_config.trailing.offset_pct`: float `[0.0, 1.0]`.
  - `exit_config.tp1_close_pct`: float `[10.0, 100.0]`.
  - `exit_config.max_hold_seconds`: int `[300, 7200]`.
  - Numeric test: `isinstance(base, (int, float)) and not isinstance(base, bool)`.
  - Skip any field absent from the base dict; skip bool/string conditions.
  - **NEVER** emit `indicator`/`module`/`operator`/`timeframe` keys.
  - Return list **sorted by `field_path`** (determinism/reproducibility).
- [x] `suggest(trial: optuna.Trial, space: list[ParamSpec]) -> dict[str, float | int]`: for each
      `ParamSpec`, call `trial.suggest_float(field_path, low, high)` or
      `trial.suggest_int(field_path, low, high)` per `kind`; after sampling, if both
      `take_profit.value` and `take_profit_2.value` are present in the result, clamp
      `take_profit_2.value = max(sampled_tp2, sampled_tp1)`.
- [x] This file imports `optuna` **only inside `suggest()`'s type hint** — actually, per spec
      "Module Isolation", **only `optimizer.py` may import optuna**. So type-hint `trial` as
      `"optuna.Trial"` under `TYPE_CHECKING` guard (`from __future__ import annotations` +
      `if TYPE_CHECKING: import optuna`) so `search_space.py` has **zero runtime optuna import**.

**Test:** `backend_nautilus/tests/test_wfo_search_space.py` (new):
- Strategy dict with numeric conditions + one bool condition + full `exit_config` →
  `build_space` returns only allow-listed numeric field-paths; bool condition and
  indicator/module/operator/timeframe keys are absent from the result.
- `base == 0` numeric condition → excluded (skip rule).
- Same dict, two calls → identical, order-stable list (`field_path`-sorted) — determinism.
- `suggest()` with a stub trial object (a lightweight fake exposing `suggest_float`/
  `suggest_int` returning fixed values) → tp2 clamped to `>= tp1` when tp2 sampled below tp1.
- Static import check: `ast.parse(pathlib.Path(...).read_text())` on `search_space.py` — no
  `import optuna` at module top level (only inside `TYPE_CHECKING`).

**Acceptance:** all above green; `rg "^import optuna|^from optuna" backend_nautilus/analysis/wfo/search_space.py`
returns nothing outside a `TYPE_CHECKING` block.

**Depends on:** Task 2 (none functionally, but keeps design's stated order).

---

## Task 4 — `yaml_variant.py` (temp-YAML writer)

**Files:** `backend_nautilus/analysis/wfo/yaml_variant.py` (new)

- [x] `write_variant(base_dict: dict, params: dict[str, float | int], tmp_dir: str, strategy_basename: str) -> str`:
  1. `copy.deepcopy(base_dict)`.
  2. `_set_by_path(d: dict, field_path: str, value) -> None` helper: split `field_path` on `.`,
     parse `name[i]` array-index segments (regex `^(\w+)\[(\d+)\]$`), walk/mutate the nested
     dict/list in place. Must handle `required_conditions[0].value`,
     `exit_config.trailing.pct`, `optional_conditions.min_required`.
  3. For each `(field_path, value)` in `params`, call `_set_by_path`.
  4. `os.makedirs(tmp_dir, exist_ok=True)`.
  5. `yaml.safe_dump(mutated, sort_keys=True)` → write to
     `os.path.join(tmp_dir, f"{strategy_basename}.yaml")` (same basename as the base strategy
     file, so `--strategies-dir <tmp_dir>` resolves it via `_find_strategy_file`).
  6. Return the written path.
- [x] Stdlib + `pyyaml` only — **no optuna import** (this file is pure I/O + stdlib per module
      layout diagram).

**Test:** `backend_nautilus/tests/test_wfo_yaml_variant.py` (new):
- **Round-trip (acceptance-blocking, per design's Risks table):** write a variant overriding
  `exit_config.stop_loss.value`, then load it back through the **real**
  `backend_nautilus.models.strategy_loader` (or wherever `load_strategies`/equivalent lives —
  confirm exact import path by reading `strategy_loader.py` before writing this test) pointed at
  `tmp_dir`. Assert the loaded strategy's `stop_loss.value` equals the overridden value, NOT the
  base's original and NOT any schema default.
- Mutate only two fields → load back → every other field matches the base exactly (deep equality
  on the loaded dataclass/dict, excluding the two mutated leaves).
- Same base + same params, written twice to two different tmp dirs → byte-identical file content
  (determinism).
- `required_conditions[0].value` and `exit_config.trailing.pct` both settable via `_set_by_path`
  (covers both array-index and nested-dict paths).

**Acceptance:** round-trip test passes against the REAL loader (not a stub) — this is the
guard against the design's "Temp-YAML silent-default" risk.

**Depends on:** Task 3 (field-path vocabulary must match `search_space.py`'s allow-list
exactly — write this task's tests using the same paths Task 3 emits).

---

## Task 5 — Promote `run_segment` public seam in `fold_runner.py`

**Files:** `backend_nautilus/analysis/wfo/fold_runner.py`

- [x] Rename `_run_segment` → `run_segment` (drop the leading underscore, promote to public
      module API). Update its 2 call sites inside `run_fold` (`is_metrics = run_segment(...)`,
      `oos_metrics = run_segment(...)`).
- [x] Keep `_build_replay_argv` as-is (already used by both `run_fold` and the future
      `optimizer.py`) — no signature change needed, `optimizer.py` will call `run_segment`
      directly (which internally calls `_build_replay_argv`), NOT `_build_replay_argv` itself,
      per design's "Guarded reuse" decision (avoid a parallel argv path).
- [x] Wire the new `SegmentMetrics` fields from Task 2 (`profit_factor`, `calmar_ratio`,
      `max_drawdown_pct`) into `run_segment`'s return, reading them from `metrics.json` the same
      way `total_pnl_pct`/`sharpe_ratio` are read today (`float(m.get("profit_factor", 0.0))`
      etc.) — confirm these 3 keys actually exist in `metrics.json`'s schema before wiring; if
      absent, use `0.0` default consistent with existing pattern.
- [x] `run_fold`'s existing behavior (IS then OOS via `run_segment`, building `FoldResult`) is
      otherwise UNCHANGED — this is a rename + additive field wiring only.

**Test:** update `backend_nautilus/tests/test_wfo_runner.py` (existing) — replace any reference
to `_run_segment` with `run_segment`; add one assertion that `SegmentMetrics.profit_factor`,
`.calmar_ratio`, `.max_drawdown_pct` are populated (not just defaulted) when the mocked
`metrics.json` includes those keys, and correctly default to `0.0` when absent.

**Acceptance:** `pytest backend_nautilus/tests/test_wfo_runner.py backend_nautilus/tests/test_wfo_smoke.py`
green; no other file references `_run_segment` (`rg "_run_segment" backend_nautilus/` returns
only the (now-removed) old definition — should return zero matches after rename).

**Depends on:** Task 2 (SegmentMetrics fields must exist first).

---

## Task 6 — `optimizer.py` (per-fold Optuna TPE study) — CORE TASK

**Files:** `backend_nautilus/analysis/wfo/optimizer.py` (new)

- [x] `optimize_fold(spec: FoldSpec, *, base_dict: dict, strategy: str, space: list[ParamSpec], n_trials: int, fitness_metric: str, min_trades: int, seed: int, out_root: str, tmp_root: str, **replay_kwargs) -> FoldResult`.
- [x] `study = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=seed))`.
- [x] `objective(trial)` — implement each numbered step from design.md exactly, in order:
  1. `params = search_space.suggest(trial, space)`.
  2. `variant_dir = os.path.join(tmp_root, f"fold_{spec.fold_id}_trial_{trial.number}")`;
     `yaml_variant.write_variant(base_dict, params, variant_dir, strategy_basename=strategy)`.
  3. `out_dir = os.path.join(out_root, f"fold_{spec.fold_id}_trial_{trial.number}_is")`.
  4. **rmtree scope-check (named step, explicit `raise`, never bare `assert`):**
     `resolved_run_root = os.path.realpath(out_root)`;
     `resolved_out_dir = os.path.realpath(out_dir)`;
     `if not resolved_out_dir.startswith(resolved_run_root + os.sep): raise WfoError(...)`.
     Only then `shutil.rmtree(out_dir, ignore_errors=True)` + `os.makedirs(out_dir)`.
  5. **OOS-leakage runtime guard (named step, explicit `raise`):**
     `if not (date.fromisoformat(spec.is_to) < date.fromisoformat(spec.oos_from) or date.fromisoformat(spec.oos_to) < date.fromisoformat(spec.is_from)): raise WfoError(...)`.
  6. `seg = fold_runner.run_segment(seg_from=spec.is_from, seg_to=spec.is_to, strategy=strategy, strategies_dir=variant_dir, output_dir=out_dir, fold_id=spec.fold_id, segment_label=f"trial_{trial.number}_is", **replay_kwargs)`.
  7. **Two mutually-exclusive outcomes — do NOT wrap step 6 in a `try/except WfoError`:**
     - Any `WfoError` raised by `run_segment` (or by steps 4/5 above) **propagates
       unhandled** out of `objective`, out of `study.optimize(...)`, out of `optimize_fold`,
       up to the CLI. **This is the non-negotiable invariant — verify by code review that there
       is NO `except WfoError` anywhere in `objective`'s body.**
     - Only `if seg.total_trades < min_trades: raise optuna.TrialPruned()` is caught by Optuna's
       own pruning machinery (Optuna catches `TrialPruned` internally, not our code).
  8. On success: `trial.set_user_attr("params", params)`; `trial.set_user_attr("source_dir", seg.source_dir)`;
     return the fitness value selected from `seg` per `fitness_metric`
     (`sharpe_ratio` / `profit_factor` / `calmar_ratio` → map `fitness_metric` string to the
     matching `SegmentMetrics` attribute; raise `ValueError` for unrecognized names — fail fast,
     not silently default).
- [x] `study.optimize(objective, n_trials=n_trials)` — **no `catch=` kwarg** (default: don't catch
      any exception besides `TrialPruned`/`TrialPruned`-adjacent Optuna internals — confirm via
      Optuna docs that omitting `catch` means non-`TrialPruned` exceptions abort `study.optimize`
      by propagating, which is exactly the required behavior).
- [x] `n_completed = sum(1 for t in study.trials if t.state == optuna.trial.TrialState.COMPLETE)`.
- [x] `best_trial = study.best_trial`; `best_params = best_trial.user_attrs["params"]`.
- [x] Write best variant to a dedicated `tmp_root/fold_<k>_best` dir, run **one** OOS replay via
      `fold_runner.run_segment(seg_from=spec.oos_from, seg_to=spec.oos_to, ..., output_dir=out_root/fold_<k>_oos)`.
- [x] DSR: `run_inputs = load_run(best_trial.user_attrs["source_dir"], capital_override=...)`;
      `returns = trade_returns(run_inputs.trades, capital)` (confirm exact helper name/signature
      in `backend_nautilus/analysis/stats/` before wiring); `overfit_stats = run_dsr(returns, n_trials=n_completed)`.
- [x] Return `FoldResult(fold_id=spec.fold_id, is_metrics=<best trial's IS SegmentMetrics — re-derive
      from best_trial's source_dir via load_run, or re-run/cache>, oos_metrics=<oos SegmentMetrics>,
      decay_pct=0.0 (placeholder, recomputed in report.py per existing pattern), is_window=[...],
      oos_window=[...], gap_days=spec.gap_days, params=best_params,
      candidate_params=[t.user_attrs["params"] for t in study.trials if t.state == COMPLETE],
      n_completed_trials=n_completed, overfit_stats=overfit_stats)`.

**Test:** `backend_nautilus/tests/test_wfo_optimizer.py` (new) — **mock ONLY `subprocess.run`**
(monkeypatch `backend_nautilus.analysis.wfo.fold_runner.subprocess.run` to write a synthetic
`metrics.json`/`trades.json`/`equity.json` into the trial's `output_dir` and return a
`CompletedProcess(returncode=0)`), run the **real** Optuna study (seeded) and the **real**
`_build_replay_argv`/`run_segment`/`load_run`:
- Per-trial argv fidelity: assert every constructed argv contains `nautilus_trade_fill` and
  never contains `--use-nautilus-cache` (inspect the mock's captured call args).
- IS-only dates: assert every trial's argv `--from`/`--to` equals `spec.is_from`/`spec.is_to`,
  never the fold's OOS window.
- **WfoError-aborts-run test (the critical regression the gate flagged):** configure the mocked
  `subprocess.run` so that trial N (e.g. N=2 of 5) returns a `metrics.json` with
  `execution_mode="compat_fixed_slippage"` (triggers `run_segment`'s guardrail #2 → `WfoError`).
  Assert `optimize_fold(...)` **raises `WfoError`** (does NOT return a `FoldResult`, does NOT
  silently continue to trial 3, is NOT recorded as a pruned trial).
- **Pruning test:** configure some trials' synthetic `metrics.json` with `total_trades < min_trades`.
  Assert `optimize_fold` completes successfully, those trials are excluded from
  `n_completed_trials`, and `run_dsr` (patch it to capture its `n_trials` kwarg) is called with
  exactly the count of trials that were NOT pruned and did NOT error.
- **Trial-scoped isolation:** trial N and trial N-1 share strategy+IS window; assert trial N's
  `run_segment` reads only `fold_<k>_trial_<N>_is/metrics.json`, never trial N-1's leftover file
  (covered by the per-trial unique `out_dir` + rmtree-before-write in step 4).
- **rmtree scope-check:** construct an adversarial `out_dir` that would resolve outside
  `out_root` (e.g. via a monkeypatched `os.path.realpath` or a crafted symlink-free path
  manipulation) and assert `WfoError` is raised BEFORE any `rmtree` call (spy on `shutil.rmtree`
  to assert it was never invoked in that case).
- **OOS-leakage guard:** construct a `FoldSpec` where `is_to`/`oos_from` are deliberately
  overlapping and assert `optimize_fold` raises `WfoError` before any subprocess call.
- **Isolation:** all output written under `tmp_path` fixture; assert `results/` (repo root) is
  untouched after the test run.

**Acceptance:** all tests above green; `pytest -k wfo_optimizer` shows zero real subprocess
calls to the actual `run_backtest_nautilus.py` (only the mocked `subprocess.run`); code review
confirms no `except WfoError` inside `objective`.

**Depends on:** Task 3, Task 4, Task 5 (all three building blocks it composes).

---

## Task 7 — Extend `report.py` (verdict + fitness/DSR wiring)

**Files:** `backend_nautilus/analysis/wfo/report.py`

- [x] `build_report(...)` gains `fitness_metric: str = "sharpe_ratio"` param, threaded straight
      into `WfoReport(fitness_metric=fitness_metric, ...)`.
- [x] Compute top-level `WfoReport.dsr`:
      `fold_dsrs = [f.overfit_stats.dsr for f in recomputed if f.overfit_stats is not None]`;
      `dsr = min(fold_dsrs) if fold_dsrs else None` (fold-minimum; `None` when no fold carries
      `overfit_stats`, i.e. the fixed-param/non-`--optimize` path — preserves existing behavior
      byte-for-byte).
- [x] Verdict rule update: **PASS** = existing rule (`oos_profitable_count >= 2 and
      median_decay_pct > -0.40`) **AND** (`dsr is not None and dsr > 0.6`); when the existing
      rule says PASS but `dsr` fails the `>0.6` check (or is a fixed-param run where `dsr is
      None` — confirm with design: fixed-param runs never claim `--optimize`'s DSR guarantee, so
      for **non-optimize runs the DSR gate must NOT downgrade PASS**, only apply the DSR
      downgrade when `fitness_metric`/`--optimize` was actually used). Concretely: only apply the
      `dsr <= 0.6 → downgrade PASS to WARNING` rule when `dsr is not None`; leave the existing
      PASS/WARNING/FAIL logic completely unchanged when `dsr is None`.
- [x] Update the module docstring (lines 1-5, and the `dsr` reasoning在 lines 37-43) to describe
      the new dual behavior instead of "dsr always null".

**Test:** update `backend_nautilus/tests/test_wfo_report.py` (existing):
- **Backward-compat regression (mandatory per prompt):** feed `build_report` the exact same
  `FoldResult` fixtures the existing spike tests use, with `overfit_stats=None` on every fold
  (the fixed-param shape) and DO NOT pass `fitness_metric` — assert the resulting `WfoReport.dsr
  is None` and the verdict matches byte-for-byte what the current (unmodified) test asserts
  today (same PASS/WARNING/FAIL, same `oos_profitable_count`, same `median_decay_pct`).
- New: folds with `overfit_stats.dsr` values `[0.71, 0.55, 0.80]` → top-level `dsr == 0.55`
  (fold-min).
- New: `oos_profitable_count>=2 and median_decay_pct>-0.40` (existing PASS conditions met) but
  `dsr=0.55` (<=0.6) → verdict downgrades to `WARNING`, not `PASS`.
- New: same PASS conditions met, `dsr=0.71` (>0.6) → verdict stays `PASS`.
- New: `fitness_metric="calmar_ratio"` passed through → `WfoReport.fitness_metric ==
  "calmar_ratio"` while `decay_pct` is still computed from `total_pnl_pct` regardless (assert
  `decay_metric` unchanged and decay math identical to a `fitness_metric="sharpe_ratio"` run
  with the same fold data).

**Acceptance:** all above green, INCLUDING the exact byte-identical backward-compat assertion.

**Depends on:** Task 6 (needs `FoldResult.overfit_stats`/`params` populated by a real
`optimize_fold` call to sanity-check the shape, though the test itself can use fixtures
directly).

---

## Task 8 — CLI `--optimize` (`scripts/run_wfo_nautilus.py`)

**Files:** `scripts/run_wfo_nautilus.py`

- [x] Add flags: `--optimize` (store_true), `--n-trials N` (default 30), `--fitness-metric`
      (choices `sharpe_ratio`/`profit_factor`/`calmar_ratio`, default `sharpe_ratio`),
      `--min-trades M` (default 5), `--seed S` (default 42).
- [x] When `--optimize`: route each fold through `optimizer.optimize_fold(...)` instead of
      `fold_runner.run_fold(...)`; pass `base_dict` (loaded once from the resolved strategy
      YAML — reuse whatever loader call the existing non-optimize path already uses to resolve
      the strategy file), `space = search_space.build_space(base_dict)`, `n_trials`,
      `fitness_metric`, `min_trades`, `seed`.
- [x] Dry-run/confirmation wall-time estimate: extend the existing per-fold cost formula to
      `sum_over_folds(n_trials * (fixed_overhead_s + is_days * seconds_per_day) + (fixed_overhead_s + oos_days * seconds_per_day))`
      when `--optimize` is set (vs. the pre-6B `1 * IS_cost + 1 * OOS_cost` per fold). Print the
      trials-inclusive total before any subprocess is launched, gated behind the existing
      `--yes`/`input()` confirmation; `--dry-run` still only prints the plan.
- [x] `build_report(..., fitness_metric=args.fitness_metric)` when `--optimize`, else omit (uses
      the `"sharpe_ratio"` default, matching pre-6B call sites).
- [x] Confirm `main()` is still not imported as a callable anywhere in `wfo/` (spec's Module
      Isolation requirement) — this task only ADDS argparse flags and a new branch inside
      `main()`, no refactor into an importable function.

**Test:** extend or add `backend_nautilus/tests/test_wfo_cli.py` (or existing CLI test file —
check for one first; if none exists, create it):
- `--optimize --n-trials 30 --k-folds 3 --dry-run` → captured stdout includes a wall-time
  estimate reflecting `30 × IS_cost` per fold (not `1 × IS_cost`), summed across 3 folds, plus
  OOS cost; assert no `subprocess.run` call happened (mock/spy it).
- Non-`--optimize` path unchanged: existing dry-run test (if present) still passes byte-for-byte.

**Acceptance:** dry-run scenario from the spec's own example passes exactly as worded
("Optimize dry-run estimate includes trial cost").

**Depends on:** Task 6, Task 7.

---

## Task 9 — Docs / MCPT reference note

**Files:** `docs/NAUTILUS_BACKTESTER_USAGE.md` (or wherever the WFO spike is documented today —
check for an existing WFO section first) + inline docstring in `report.py` or `optimizer.py`.

- [x] Add a short note: the report MAY reference Familia A's `stats/montecarlo.py` trade-level
      permutation as supplementary evidence, explicitly labeled "NOT equivalent to a classical
      (Masters/Aronson) price-level MCPT p-value." No new permutation code is added.
- [x] Document the `--optimize` CLI flags (`--n-trials`, `--fitness-metric`, `--min-trades`,
      `--seed`) with the same table style already used for existing WFO flags.
- [x] Update `CLAUDE.md` "Estado del Proyecto" row for Paso 6 if this PR closes Familia B (leave
      as `⏳` if Familia B still has open items beyond this change — confirm scope before editing).

**Test:** none (docs-only) — grep-verify the new flags are actually documented
(`rg "n-trials|fitness-metric|min-trades" docs/NAUTILUS_BACKTESTER_USAGE.md`).

**Acceptance:** docs mention all 4 new flags + the MCPT caveat; no new permutation function
exists anywhere under `wfo/` (`rg "permut" backend_nautilus/analysis/wfo/` shows only the
docstring reference, no code).

**Depends on:** Task 8 (flags must exist to document them).

---

## Parallelization Notes

- Tasks 1 and 2 can start in parallel (independent files).
- Task 3 depends only on Task 2 conceptually (ordering), but has no hard code dependency —
  could run in parallel with Task 2 if desired; kept sequential here for review simplicity.
- Task 4 must follow Task 3 (shares field-path vocabulary).
- Task 5 must follow Task 2 (needs the new `SegmentMetrics` fields).
- Task 6 is the integration point — hard-blocked on Tasks 3, 4, 5 all being done.
- Task 7 can start once Task 2's `WfoReport`/`FoldResult` shape is final — doesn't strictly need
  Task 6 to be code-complete, only needs the contract shape, so 6 and 7 COULD run in parallel by
  two agents if using fixture-only `FoldResult`s. Kept sequential here to avoid merge risk on a
  single-writer PR.
- Task 8 needs both 6 and 7 finished (calls `optimize_fold` and `build_report`).
- Task 9 is docs-only, last.

**Sequential chain (safe default):** 1 → 2 → 3 → 4 → 5 → 6 → 7 → 8 → 9.
**Parallel-capable pairs (if using 2 writers on isolated branches):** (1, 2) in parallel;
(6, 7) in parallel once 2-5 are merged.

---

## Review Workload Forecast

| Metric | Estimate |
|---|---|
| New files | 4 (`search_space.py`, `yaml_variant.py`, `optimizer.py`, `test_wfo_optimizer.py`) + 3 new test files (`test_wfo_contracts.py`, `test_wfo_search_space.py`, `test_wfo_yaml_variant.py`) |
| Modified files | 5 (`contracts.py`, `fold_runner.py`, `report.py`, `run_wfo_nautilus.py`, `requirements-nautilus.txt`) + 2 modified test files (`test_wfo_runner.py`, `test_wfo_report.py`) + docs |
| Estimated changed lines | ~950-1300 (optimizer.py alone ~180-220 LOC + its test ~250-300 LOC; search_space.py ~90 LOC + test ~120 LOC; yaml_variant.py ~60 LOC + test ~100 LOC; contracts/fold_runner/report/CLI diffs ~150 LOC combined) |
| 400-line budget risk | **High** — total exceeds 400 changed lines by ~2-3x if delivered as one PR |
| Chained PRs recommended | **Yes** |
| Decision needed before apply | **Yes** — delivery_strategy/chain_strategy must be resolved before `sdd-apply` starts |

**Suggested natural PR split** (respects the dependency chain above):

1. **PR1 — Foundation:** Task 1 (Optuna pin) + Task 2 (contracts) + their tests.
   Small, low risk, easy to review in isolation.
2. **PR2 — Search space + variant writer:** Task 3 + Task 4 + tests. Pure/no-I/O-side-effect
   logic, self-contained, the round-trip test is the key reviewable invariant.
3. **PR3 — Runner promotion + optimizer core:** Task 5 + Task 6 + tests. This is the highest-risk
   PR (the `WfoError`-vs-`TrialPruned` control flow) — recommend a dedicated fresh-context
   review/judgment-day pass on this PR specifically given it is the fidelity-critical piece.
4. **PR4 — Report + CLI + docs:** Task 7 + Task 8 + Task 9 + tests. Includes the mandatory
   backward-compat regression assertion.

Recommend **`chain_strategy=stacked-to-main`** if the team wants fast iteration/merge per PR,
or **`feature-branch-chain`** if rollback control across the whole Familia B feature is
preferred given PR3's fidelity-critical nature.

---

## Design Ordering Reference (for traceability)

Per design.md "Ordering & Deps for Tasks":
1. Pin `optuna==4.9.0` → **Task 1**
2. Extend `contracts.py` → **Task 2**
3. `search_space.py` + tests → **Task 3**
4. `yaml_variant.py` + tests → **Task 4**
5. Promote `run_segment` public seam in `fold_runner.py` → **Task 5**
6. `optimizer.py` + mocked-subprocess tests → **Task 6**
7. Extend `report.py` (verdict+fitness) → **Task 7**
8. CLI `--optimize` + dry-run estimate + confirmation → **Task 8**
9. Docs/MCPT reference note → **Task 9**

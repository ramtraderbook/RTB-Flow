# Tasks: Module 3.3 Technical Audit + Hardening

## Slice 0 — Audit (done)
- [x] 0.1 4 code-mappers (volatility / momentum / trend-MA / infra) + OSS research vs Nautilus Cython source.
- [x] 0.2 Verify: WMA=SMA (weights=None), roc_ absent from _TECHNICAL_PREFIXES, ATR/RSI default non-Wilder.

## Pass A — actor value/convention fixes (P1 bugs + P2 Wilder), TDD numeric
- [x] A.1 WMA: `WeightedMovingAverage(20, weights=<normalized [1..20]>)` → real linear WMA. RED numeric test (ramp 1..20 → 13.667, not 10.5).
- [x] A.2 ATR → Wilder: `AverageTrueRange(14, ma_type=MovingAverageType.WILDER)`. RED numeric test vs Wilder RMA reference.
- [x] A.3 RSI → Wilder: `RelativeStrengthIndex(14, ma_type=MovingAverageType.WILDER)`. RED numeric test vs Wilder RSI reference (~57.28 on the mappers' synthetic series, not 64.35).
- [x] A.4 Keltner internal ATR → Wilder: `KeltnerChannel(20, 2.0, ma_type_atr=MovingAverageType.WILDER)` (middle stays EMA). RED test.
- [x] A.5 DMI → DI%: publish `dmi_plus/minus_{tf}` = `100 · smoothed(±DM) / ATR_wilder` (canonical 0–100 DI+/DI-), not raw DM. Reuse a Wilder ATR(14). RED numeric test (range 0–100 + reference). ADX deferred.
- [x] A.6 Actor docstring fixes: BB middle "(EMA)" → SMA (+ typical-price/pop-std note); "22 keys" → 23; "absent or 0.0" → "absent (None) until initialized". Remove dead `data_dir` param + hardcoded path (update `engine_runner` callers).

## Pass B — integration / advertise / hygiene / tests (P1 roc_ + P3), TDD
- [x] B.1 roc_: add `"roc_"` to `actor_planner._TECHNICAL_PREFIXES`. RED test: `_actors_for_ref` roc_ (non-technical module) → {TechnicalIndicatorsActor}. + guard test: every `expected_keys` family prefix is covered by `_TECHNICAL_PREFIXES`.
- [x] B.2 Advertise 3.3 in `semantic_catalog.yaml` (new `technical:` section) + `docs/BACKTEST_INDICATOR_TIERS.md` (families with Wilder + warmup notes). Regression test `tests/test_technical_catalog.py`. (JD-corrected — see JD fixes below: family is type-specific technical_momentum/volatility/trend, and only `ema_1D_200` stays omitted → 114 advertised.)
- [x] B.3 High-TF warmup silent-dead: explicit per-(key,TF) warmup caveat in `coverage_matrix`; corrected the false "14 días" claim in `MODULO_3_3_TECHNICAL_INDICATORS.md` to day-equivalents; documented `initialized`≠converged buffer.
- [x] B.4 Exception path: rate-limited `logger.warning` (not DEBUG) on repeated `handle_bar`/`update_raw` failures (first 3 per (indicator,tf), then throttled; `continue` preserved). RED freeze/exception test.
- [x] B.5 Test hardening: numeric-reference assertions (Pass A, kept), a two-run determinism test, a freeze/observability test; replaced the theatrical `test_no_wallclock_in_on_bar` with a real AST guard over `technical_actor.py`.

## Pass B — JD-confirmed advertising/discovery fixes (dual-blind found advertising broken end-to-end)
- [x] JD-HIGH-1 Poison pill: `strategy_validator.VALID_MODULES` lacked `"technical"` → every `module: technical` condition was rejected AND `autocorrect_modules_from_catalog` rewrote correct conditions into a guaranteed failure. Added `"technical"` to `VALID_MODULES` (aligns with `actor_planner.TECHNICAL_MODULE`). End-to-end verified: manual `{module: technical, indicator: rsi_5m}` now passes `validate_strategy_dict_with_catalog` and resolves via the flat RegistryAdapter. No module-dispatch ripple (VALID_MODULES only referenced inside strategy_validator).
- [x] JD-HIGH-2 LLM bridge: added the 114 technical keys to `indicator_catalog._NAUTILUS_ONLY_BRIDGE_NAMES` (module `"technical"`) + a `technical` entry to `_MODULE_MODES` so the LLM prompt catalog actually offers them (semantic_catalog advertising alone was insufficient). Regression test `tests/test_technical_bridge.py`.
- [x] JD-HIGH-3 Vacuous test: `test_technical_condition_passes_catalog_validation` filtered only `"no existe"` errors → green while validation rejected. Now asserts full validity (zero errors) — a real end-to-end guard.
- [x] JD-MED-1 Over-omission: re-added `ema_4h_200` (~33d), `sma_1D_50` / `ema_1D_50` (~50d) to the catalog (family technical_trend) WITH long-warmup caveats; only `ema_1D_200` (~200d) stays omitted. Updated the honesty test to assert only `ema_1D_200` absent and the 3 re-added present with caveat. Also added the 3 to the bridge.
- [x] JD-MED-2 Docs: corrected `BACKTEST_INDICATOR_TIERS.md` family `market_structure` → technical_momentum/volatility/trend; moved DMI from the 50-bar to the 14-bar warmup row in `MODULO_3_3_TECHNICAL_INDICATORS.md` (DirectionalMovement(14)+ATR(14) → DI% at ~14 bars).
- [x] JD-LOW-1 `_warn_indicator_failure`: reset the per-(indicator,tf) counter on a SUCCESSFUL update so a later transient burst warns again (keeps rate-limiting).
- [x] JD-LOW-2 AST guard broadened to flag bare-name calls of banned functions (`from time import time; time()`) and banned from-imports (perf_counter, etc.), not just attribute calls.

## Pass C — operator-facing selectability (finding #10 follow-up: the two REAL entry points)
Prior passes wired `technical` through validation (`VALID_MODULES`), the LLM bridge/catalog
(`_NAUTILUS_ONLY_BRIDGE_NAMES`, `_MODULE_MODES`, 114 keys) and semantic advertising — but a JD
review found the two ACTUAL delivery surfaces still excluded it, so it was end-to-end reachable
only by hand-crafting an API payload, not selectable by an operator. This pass closes that.
- [x] C.1 CLI: add `"technical"` to `scripts/llm_generator.py` `ALLOWED_MODULES` (+ corrected the
      `_resolve_modules` argparse error message to list `technical`). `--modules technical`,
      `--modules general,orderflow,technical`, and `--modules all` now parse and flow into the run.
      Test `tests/test_llm_generator_technical_module.py` (ALLOWED_MODULES membership + `_resolve_modules`
      accepts technical solo/combined/all + rejects bogus).
- [x] C.2 Web UI: add `{ value: 'technical', label: 'Técnicos (RSI, MACD, ATR…)' }` to
      `ConfigPanel.tsx` `LLM_MODULE_OPTIONS` (LLM tab module checkboxes). Test
      `ConfigPanel.technicalModule.test.jsx` (option renders in LLM tab + selecting it puts
      `technical` into `llm.indicator_filters.modules`). 2 passed.
- [x] C.3 Consistency: `prompt_builder.py` `_all_possible_modules` extended to include `technical`
      so the LLM prompt's "excluded modules" note stays accurate when technical is off.
- [x] C.4 FIX 3 re-confirm: `backend/generator/models.py` non-empty `indicator_filters.modules`
      check does NOT restrict module VALUES to a closed set (no technical exclusion). Full chain
      re-verified end-to-end under the venv: (a) CLI `_resolve_modules('technical')` → `['technical']`;
      (b) `build_allowed_catalog_from_registry(modules=['technical'])` surfaces 114 technical keys
      incl `rsi_5m`; (c) a `module: technical` condition passes the `validate_strategy_dict_strict`
      module-permission gate when `technical ∈ allowed_modules`.
- [x] C.5 Surprise noted: a THIRD hardcoded module list exists — the AUTO/combinator tab in
      `ConfigPanel.tsx` (~L1541, `[{id:'orderflow'},{id:'depth'},{id:'general'}]`). That is the
      non-LLM combinatorial generator (`StrategyCombinator`), a different pipeline, and is OUT OF
      SCOPE for the LLM Generator entry points targeted here — flagged for a future decision, NOT
      changed.

## JD
- [x] Dual-blind (fable + sonnet) + lenses per risk; adjudicate; iterate to green. (Confirmed fixes applied above.)

## Verification
```bash
cd <worktree> && C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_technical_indicators.py backend_nautilus/tests/test_actor_planner.py \
  backend_nautilus/tests/test_coverage_matrix.py -q
```

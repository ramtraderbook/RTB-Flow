# Proposal: Module 3.3 (Technical) Forensic Audit + Hardening

## Intent

Forensic audit of Module 3.3 — `TechnicalIndicatorsActor`, a single actor wrapping
NautilusTrader built-in indicators (23 keys × 5 TFs = 115): ATR, Bollinger,
Donchian, Keltner, RSI, Stochastics, ROC, MACD, EMA/SMA/WMA, DMI. Nautilus-native,
NO Legacy counterpart → cross-engine parity is N/A; the lens is: does it publish the
CANONICAL value, determinism, look-ahead, honest warmup, silent-dead. Verified
against the NautilusTrader Cython source (momentum/trend/volatility/averages.pyx)
and hand/pandas references.

## Framing (drives disposition)

The module is currently **published but UNUSED**: the 115 keys are routable
(`actor_planner`, `coverage_matrix "ready"`) but are ABSENT from the LLM/discovery
surfaces (`semantic_catalog.yaml`, combinator, archetypes, `BACKTEST_INDICATOR_TIERS.md`)
and **no production YAML references any of them**. So NO current strategy is
affected — which makes this the ZERO-RISK moment to align conventions (Wilder) before
any strategy calibrates against non-canonical values. User chose full hardening
(P1+P2+P3) to make 3.3 correctly usable.

## Certified clean
No look-ahead (bar-close only), no wall-clock, deterministic, flat registry (no
key-drop), uninitialized reads → None (not a false 0.0). RSI ×100 scaling CORRECT.
MACD `update_raw(close)` workaround JUSTIFIED (`handle_bar` genuinely produces a
different/wrong value; `update_raw` == EMA12−EMA26 exactly). Stochastics (0–100) and
Donchian canonical.

## Findings & disposition

| # | Sev | Finding | Disposition |
|---|-----|---------|-------------|
| 1 | HIGH | `wma_{tf}_20` is `WeightedMovingAverage(20)` with `weights=None` → Nautilus treats None as an UNWEIGHTED mean → it is an SMA(20), not a weighted MA (empirically 10.5 vs 13.667). Advertised/named as WMA. | **Fix (P1)** — pass explicit normalized linear weights `[1..20]`. Numeric RED test. |
| 2 | MED | `roc_` is absent from `actor_planner._TECHNICAL_PREFIXES` (all other technical prefixes present); a `roc_*` ref not labeled `module: technical` fails to route → blocked (strict) / unscheduled (warn). (roc_ IS in `coverage_matrix`.) | **Fix (P1)** — add `"roc_"` to `_TECHNICAL_PREFIXES`. RED test. |
| 3 | MED | ATR is `AverageTrueRange(14)` default `ma_type=SIMPLE` → SMA-of-TR, not Wilder RMA (TradingView/classic ATR). Keltner's internal ATR likewise SMA(20). | **Fix (P2)** — `ma_type=WILDER` (ATR + Keltner `ma_type_atr`). Numeric RED test vs Wilder ref. |
| 4 | MED | RSI is `RelativeStrengthIndex(14)` default `ma_type=EXPONENTIAL` → EMA-RSI, not Wilder (64.35 vs 57.28 Wilder; ~7pt vs TradingView). Doc claims "equivalente al RSI clásico". | **Fix (P2)** — `ma_type=WILDER`. Numeric RED test vs Wilder RSI. Fix doc. |
| 5 | MED | `dmi_plus/minus_{tf}` = `DirectionalMovement(14).pos/.neg` = smoothed raw +DM/−DM in PRICE UNITS (no ATR normalization, no DI%, no ADX). Named "DI+/DI-" (implies 0–100). | **Fix (P2)** — normalize to canonical DI% = `100·smoothed(±DM)/ATR` using the Wilder ATR. ADX deferred (new key/family — follow-up). |
| 6 | MED | Bollinger uses typical price (H+L+C)/3 + population std; actor docstring calls the middle "(EMA)" — it is an SMA. | **Fix (P1 doc + P3 note)** — correct docstring to SMA; document typical-price/population-std in MODULO_3_3. |
| 7 | HIGH | High-TF long-period MAs never initialize in realistic windows: `ema_1D_200` (200 days), `ema_4h_200` (~33d), `sma_1D_50`/`ema_1D_50` (50d). Advertised `"ready"`; doc says "14 días de warmup alcanza para todos" — FALSE. | **Fix (P3)** — explicit per-(key,TF) warmup caveat in `coverage_matrix`; correct the doc to day-equivalents; keep keys but flagged. |
| 8 | MED | `initialized` ≠ converged: EMA/Wilder/MACD seed from the FIRST value → the first ~period values published as valid are biased-early (needs ~3–5×period). | **Fix (P3 doc)** — document a convergence buffer for EMA/Wilder-based keys. |
| 9 | MED | Per-indicator `try/except → logger.debug` in `_update_indicators` → a raising indicator FREEZES at its last value and re-publishes it silently (same class as the 3.0 VWAP freeze). | **Fix (P3)** — rate-limited `logger.warning` on repeated failures; add a freeze/exception test. |
| 10 | MED | Inverse silent-dead: all 115 keys computed + routable but absent from `semantic_catalog`, combinator, archetypes, `BACKTEST_INDICATOR_TIERS.md` → undiscoverable by the LLM Generator and humans. Follow-up JD pass found the two ACTUAL operator-facing entry points still excluded `technical` from the *selectable* module set: the CLI `--modules` allow-list (`scripts/llm_generator.py:80`) rejected it with an argparse error, and the web UI module checkboxes (`frontend/src/components/generator/ConfigPanel.tsx`, `LLM_MODULE_OPTIONS`) never offered it — so advertising + bridge alone left `technical` un-selectable in practice. | **Fix (P3)** — advertise the families in `semantic_catalog` + `BACKTEST_INDICATOR_TIERS` with warmup + convention notes (or the never-init high-TF keys flagged). **Plus: wire `technical` into both real entry points** — add it to `ALLOWED_MODULES` (CLI) and `LLM_MODULE_OPTIONS` (web UI) so an operator can actually select it; the runtime/validation/bridge/catalog path already carries `technical` keys once the module is requested (end-to-end verified). |
| 11 | LOW | `data_dir` `__init__` param is dead (only set, never read) + hardcoded `C:/Users/ramir/...` default. | **Fix (P1)** — remove the param + drop callers' argument. |
| 12 | LOW | Docstrings say "22 keys/TF" (real = 23); "before init keys absent OR hold 0.0" (real = always absent→None). Tests assert only range/presence (semi-vacuous; `if x is not None` guards skip-not-fail; theatrical wall-clock test). | **Fix (P1 doc + P3 tests)** — correct 22→23 and absent→None; add numeric-reference + determinism + freeze tests. |

## Scope
### In Scope
- P1: findings #1, #2, #6(doc), #11, #12(doc).
- P2: findings #3, #4, #5 (Wilder alignment + DMI DI%). Changes VALUES — safe now (unused).
- P3: findings #7, #8, #9, #10, #12(tests).
- P3 (finding #10, operator surfaces): making `technical` a **selectable** module in the Strategy Generator's two real entry points — CLI `--modules technical` (`scripts/llm_generator.py`) and the web UI module checkboxes (`ConfigPanel.tsx`). This corrects the earlier "end-to-end only via API/bridge" caveat: the LLM prompt catalog carried the keys, but neither operator-facing selector exposed the module. Now both do.

### Out of Scope
- **ADX** as a new `adx_{tf}` key/family (follow-up — needs DX + second Wilder smoothing + its own catalog entry).
- Any change to the replay/fidelity path (none needed — the module is fidelity-clean).

## Success Criteria
- `wma_{tf}_20` is a real linearly-weighted MA (numeric test). `roc_` routes via the planner prefix.
- ATR, RSI, Keltner-ATR use Wilder; `dmi_plus/minus` are canonical DI% (0–100) — all with numeric reference tests.
- High-TF never-init keys carry an explicit warmup caveat; the false "14 días" doc claim is corrected.
- Exception path logs at WARNING + is covered by a freeze test.
- The 3.3 families are advertised (or explicitly flagged) in the discovery surfaces.
- Doc contradictions (22-vs-23, absent-vs-0.0, BB "(EMA)") fixed; test suite has numeric + determinism + freeze coverage.

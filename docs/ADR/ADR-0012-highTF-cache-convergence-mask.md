# ADR-0012 — High-TF Convergence Mask: emit None until converged (cache + everywhere)

**Status:** ACCEPTED / IMPLEMENTED (cribado-cache-hardening WU8, 2026-07-15 — actor-level gate,
warmup-default verification, and doc updates were already shipped in `b42913f` "feat(indicators):
high-TF convergence mask + Stochastic/ROC decisions + order-flow improvements"; this WU's own
contribution was the missing `test_chunk_warmup_boundary.py` chunk-boundary regression extension
(§4 checklist item, VENV-GATED) plus this status flip. See §4 for the per-item implementation
status.)
**Date:** 2026-07-11
**Owner decision:** mask non-convergent high-TF keys to `None` in the Cribado cache + moderate warmup bump (~50–60 days, NOT 90–200).

## Problem

The Cribado cache is built in chunks (`scripts/build_cache_nautilus.py`, default 30d chunk + 14d warmup). At a chunk's save-window START an indicator has seen only `warmup_days` of history. Long-lookback high-TF keys (EMA-200 1D needs ~200 daily bars just to *initialize*; BOCPD posterior memory ≈ hazard λ = 250 bars) can never converge inside the warmup, so their cached values are **chunk-boundary artifacts**: `initialized == True` but the value is cold-start-biased, and the bias differs per chunk → non-reproducible pseudo-signal.

`initialized ≠ converged`: recursive smoothers (EMA/Wilder RMA/MACD/BOCPD) seed from the first sample and stay early-biased for ~3× their period. Finite-window indicators (SMA/WMA/Donchian/Stoch/ROC/BB) are exact the moment the window fills — init == converged.

## 1. Convergence table

Convergence standard: **finite-window** = window bars (exact at init). **Recursive** = ~3× the slowest EMA/RMA period feeding it (chained: init of upstream + 3× slowest). **BOCPD** = hazard run-length memory λ = 250 bars (`CHANGEPOINT_HAZARD_RATE = 1/250`, `changepoint.py`).

Bars/day: 5m = 288 · 15m = 96 · 1h = 24 · 4h = 6 · 1D = 1. Verdicts assume the recommended **warmup = 60 days** (§2). Key catalog = `TechnicalIndicatorsActor.expected_keys()` (26 keys × 5 TFs) + `changepoint_{prob,detected,run_length}_{tf}`.

| Key family | Type | Converge bars | 5m | 15m | 1h | 4h | 1D |
|---|---|---|---|---|---|---|---|
| `roc_{tf}` (14) | finite | 15 | KEEP (0,05d) | KEEP (0,16d) | KEEP (0,6d) | KEEP (2,5d) | KEEP (15d) |
| `stoch_{tf}_k/_d` (14,3) | finite | 17 | KEEP | KEEP | KEEP | KEEP (2,8d) | KEEP (17d) |
| `donchian_{tf}_*` (20) | finite | 20 | KEEP | KEEP | KEEP | KEEP (3,3d) | KEEP (20d) |
| `bb_{tf}_*` (SMA-20 + pop σ, 4 keys) | finite | 20 | KEEP | KEEP | KEEP | KEEP (3,3d) | KEEP (20d) |
| `wma_{tf}_20` | finite | 20 | KEEP | KEEP | KEEP | KEEP (3,3d) | KEEP (20d) |
| `sma_{tf}_50` | finite | 50 | KEEP | KEEP | KEEP (2,1d) | KEEP (8,3d) | KEEP (50d) |
| `atr_{tf}` (Wilder 14) | recursive | 42 | KEEP | KEEP | KEEP (1,75d) | KEEP (7d) | KEEP (42d) |
| `rsi_{tf}` (Wilder 14) | recursive | 42 | KEEP | KEEP | KEEP | KEEP (7d) | KEEP (42d) |
| `dmi_plus/minus_{tf}` (Wilder 14 + ATR-14 gate) | recursive | 42 | KEEP | KEEP | KEEP | KEEP (7d) | KEEP (42d) |
| `adx_{tf}` (DMI init 14 + DX seed 14 + RMA settle ≈ 6×14) | recursive chain | ~84 | KEEP (0,3d) | KEEP (0,9d) | KEEP (3,5d) | KEEP (14d) | **MASK (84d)** |
| `ema_{tf}_20`, `keltner_{tf}_*` (EMA-20 + Wilder ATR-20) | recursive | 60 | KEEP | KEEP | KEEP (2,5d) | KEEP (10d) | KEEP (60d, borderline — converges exactly at window start) |
| `ema_{tf}_50` | recursive | 150 | KEEP (0,5d) | KEEP (1,6d) | KEEP (6,25d) | KEEP (25d) | **MASK (150d)** |
| `ema_{tf}_200` | recursive | 600 | KEEP (2,1d) | KEEP (6,25d) | KEEP (25d) | **MASK (100d)** | **MASK (600d)** |
| `macd_{tf}` (slowest EMA-26) | recursive | ~78 | KEEP (0,3d) | KEEP (0,8d) | KEEP (3,25d) | KEEP (13d) | **MASK (78d)** |
| `macd_signal/hist_{tf}` (EMA-9 of MACD line, chained) | recursive chain | ~87 | KEEP | KEEP | KEEP (3,6d) | KEEP (14,5d) | **MASK (87d)** |
| `changepoint_{prob,detected,run_length}_{tf}` (BOCPD, λ=250) | posterior memory | 250 | KEEP (0,9d) | KEEP (2,6d) | KEEP (10,4d) | KEEP (41,7d) | **MASK (250d)** |

## 2. Recommended cache warmup: `--warmup-days 60` (was 14)

- **60 rescues** (vs today's 14): `atr/rsi/dmi_1D` (42d), `sma_1D_50` (50d), `ema_1D_20` / `keltner_1D_*` (60d), `changepoint_*_4h` (41,7d), `ema_4h_50` (25d), `ema_1h_200` (25d), `adx_4h` (14d), `macd*_4h` (13–14,5d).
- **50 would drop** `sma_1D_50`, `ema_1D_20`, `keltner_1D_*` → 60 is the sweet spot in the owner's 50–60 band.
- **60 does NOT rescue** (masked regardless, per table): `ema_4h_200` (100d), `ema_1D_50` (150d), `macd_1D` / `macd_signal_1D` / `macd_hist_1D` (78–87d), `adx_1D` (84d), `ema_1D_200` (600d), `changepoint_*_1D` (250d). Rescuing these needs 90–250d warmup — explicitly rejected by the owner (build cost, and `ema_1D_200` is already catalog-omitted as unreachable in `docs/MODULO_3_3_TECHNICAL_INDICATORS.md`).
- **Build cost:** per 30d chunk the replay grows from 44d to 90d (~2×). Mitigation (optional, operator's call): `--chunk-days 60` restores a 2:1 replay:saved ratio. `cache_routes.py` already caps `warmup_days ≤ 90` — 60 fits.

## 3. Where the mask lives — Decision

| Option | Tradeoff | Decision |
|---|---|---|
| **(a) Actor-level converged gate** — each actor counts bars fed and publishes `None` (key absent) until its convergence threshold | Single code path; identical in backtest, Cribado build, fresh Replay, live, and live-after-restart; self-correcting; touches indicator actors | **CHOSEN** |
| (b) Cache-snapshot blocklist — `BarSnapshotActor` nulls a static key list | Smaller diff, cache-only; but **backtest ≠ live** (live/Replay would still publish biased values the cache calls None), couples the snapshot writer to indicator internals, breaks cache-vs-fresh spot_check parity (the two lanes would legitimately differ), doesn't self-correct after a live restart | REJECTED — violates the inviolable fidelity rule (CLAUDE.md "Fidelity": one code path) |

**How (a) tracks convergence deterministically (no wall-clock):**

- **Technical actor** (`technical_actor.py`): a module-level `_CONVERGE_BARS: dict[str, int]` (per indicator attr, values from §1; finite-window indicators get threshold == their window, making the gate a no-op vs `initialized`). Per-(indicator, tf) counter of **successful feeds**, incremented exactly where the existing success branches already live (`else:` of `handle_bar`, and the `macd_updated_this_bar` / `dmi_updated_this_bar` sites — same semantics that already guard macd_signal/adx double-feeding, so no double count). Bar closes are sim-time events → the counter is bit-deterministic and identical live/backtest. Publish gate in `_publish` (and `get_indicators`) becomes `initialized AND fed_count >= _CONVERGE_BARS[name]`. Counters INCLUDE the init bars (threshold 3×period ≥ period), so this composes with — never duplicates — the existing `initialized` gate.
- **BOCPD** (`changepoint.py`): `_TfState.n_obs` already counts observations. Add `CHANGEPOINT_CONVERGE_BARS = 250` (= 1/hazard) and gate `get_all_indicators` on `n_obs >= 250` instead of `CHANGEPOINT_WARMUP_BARS = 20` (keep 20 as the inner fail-closed floor; the outer gate subsumes it). Gate **all three keys** — today `changepoint_run_length_{tf}` leaks `n_obs - 1` during warmup, which in a chunked build is chunk-relative (an artifact of where the chunk started), exactly the class of bug this ADR closes.
- **Live behavior change (intended):** after any live/paper restart these keys are None until re-converged — honest, and identical to what the backtest sees. `FreshnessTracker`/YAML conditions already treat missing keys as "condition not met".

## 4. Implementation checklist (for sdd-apply)

| # | File | Change | Status |
|---|---|---|---|
| 1 | `backend_nautilus/indicators/technical/technical_actor.py` | Add `_CONVERGE_BARS` table + per-(indicator, tf) fed-counters; gate `_publish()` and `get_indicators()` on `initialized AND converged`; update module docstring | DONE (`b42913f`) |
| 2 | `backend_nautilus/indicators/orderflow/changepoint.py` | Add `CHANGEPOINT_CONVERGE_BARS = 250`; gate `get_all_indicators()` (all 3 keys incl. `run_length`) on `n_obs >= CHANGEPOINT_CONVERGE_BARS`; update docstring | DONE (`b42913f`) |
| 3 | `backend_nautilus/indicators/orderflow/changepoint_actor.py` | No logic change expected (gate lives in the detector) — verify only | VERIFIED, no-op (gate lives entirely in `changepoint.py`) |
| 4 | `scripts/build_cache_nautilus.py` | `--warmup-days` default 14 → 60 (help text + chunk-alignment warning text) | DONE (`b42913f`, confirmed still 60 as of cribado-cache-hardening WU8) |
| 5 | `backend_nautilus/backtest/nautilus_cache.py` (≈L261) | `warmup_days: int = 14` → 60 | DONE (`b42913f`, confirmed) |
| 6 | `backend/api/cache_routes.py` (≈L400/L593) | Nautilus build endpoint default `warmup_days 14 → 60` (validation cap 90 unchanged); align the frontend CachePanel Nautilus-lane warmup default if hardcoded | DONE — L593 (Nautilus `/build-nautilus`, `NautilusBuildBody`) = 60; the LEGACY `/build` + `BuildBody` pair was intentionally left at 14 (out of ADR-0012 scope) and has since been **deleted entirely** by the 3.8b retirement, so no legacy warmup default survives to diverge; frontend `CachePanel.tsx` `warmupDays` state already defaults to 60 with an explicit ADR-0012 comment |
| 7 | `docs/MODULO_3_3_TECHNICAL_INDICATORS.md` | Rewrite "Warmup natural" section: converge≠init table, masked-key list, new 60d cache default | DONE (`b42913f`) |
| 8 | `docs/BACKTEST_INDICATOR_TIERS.md` | List the 10 newly-always-None-in-cache keys (§5) + which keys need windows ≥ their converge-days in fresh Replay | DONE (`b42913f`) |
| 9 | `docs/NAUTILUS_BACKTESTER_USAGE.md` | New warmup default + rebuild note | DONE (`b42913f`) |

**Regression tests** (`backend_nautilus/tests/`):
- `test_technical_convergence_gate.py`: feed synthetic bars — key absent (registry None) at bar `converge−1`, published at bar `converge`; finite-window keys unchanged vs today (gate no-op); two identical runs bit-exact. **DONE** (pre-existing, VENV-GATED — needs `nautilus_trader`).
- `test_changepoint_convergence_gate.py`: `changepoint_prob/detected/run_length_{tf}` all None until obs 250, values from obs 250 onward. **DONE** (pre-existing, sys-py — no engine dependency, `ChangepointDetector` is pure Python).
- Extend `test_chunk_warmup_boundary.py` (or sibling): with warmup=60/chunk=30 synthetic build, at the FIRST save-window snapshot `ema_1D_200`, `ema_1D_50`, `macd_1D`, `adx_1D`, `changepoint_prob_1D` are None; a converged low-TF key (e.g. `ema_5m_20`) is present. **DONE** (cribado-cache-hardening WU8 — `TestWarmup60Chunk30ConvergenceBoundary`, VENV-GATED; this was the one genuinely missing item this WU closed). Note: drives the actor/detector directly at the exact fed-bar counts a real 60-day-warmup chunk boundary produces per TF, rather than a full engine `_build_chunk` replay (out of reach for a fast unit test) — see the test file's scope-note docstring.
- Cache-vs-fresh spot_check parity stays green by construction (gate is shared by both lanes) — asserted in the boundary test via two independent actor instances fed the identical bar sequence (bit-exact proxy for cache-vs-fresh, since both lanes are literally the same code path per §3's design).
- **Mandatory follow-through:** this changes published values → `code_hash` bump → **rebuild the Cribado cache** after merge (already accounted for by cribado-cache-hardening WU2's `CACHE_SCHEMA_VERSION`/hash-coverage work landing in the SAME branch).

## 5. Blast radius / non-goals

- **Untouched:** Módulo 3.2 depth actors (`backend_nautilus/indicators/depth/`), L2/recorders, `SimulatedExchange` fills, exits (ADR-0009), Legacy engine (`backend/indicators/`), `BarSnapshotActor` capture logic (no blocklist — that was option (b)).
- **Low-TF keys (5m/15m/1h) in the cache:** unchanged — all converge well inside 60d warmup, so every saved snapshot carries the same values as today. In *fresh short replays* the first `converge-bars` of the window now honestly read None instead of a biased value (e.g. `ema_5m_200` first ~2,1d) — accepted, that's the point.
- **Newly always-None in the cache (10 keys)** — feed §8 of the checklist: `ema_4h_200`, `ema_1D_200`, `ema_1D_50`, `macd_1D`, `macd_signal_1D`, `macd_hist_1D`, `adx_1D`, `changepoint_prob_1D`, `changepoint_detected_1D`, `changepoint_run_length_1D`.
- **Non-goals:** no kline pre-seeding of 3.3 (would need a second data path — fidelity risk, separate ADR if ever), no per-strategy dynamic warmup, no rescue of 1D long-lookback keys (use lower TFs or the Legacy live feed for those reads).

## Open questions

- [ ] Bump default `--chunk-days` 30 → 60 alongside (build-cost mitigation), or leave to the operator?
- [ ] `ema_1D_20`/`keltner_1D_*` converge exactly at the 60d boundary — accept (3× is already conservative) or round warmup to 63d? Recommendation: accept 60.

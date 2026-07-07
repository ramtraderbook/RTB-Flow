# Exploration: p0-wire-orderflow-signals

> Reconstructed from Engram `sdd/p0-wire-orderflow-signals/explore` (#2736). The
> explore phase had no file-write tool; this file mirrors that artifact verbatim.

## Current State

This is a WIRING change (no new detection algorithms). Three pre-verified facts are the
starting point (see task context); this exploration maps the exact integration points.

### 1. Registry publish wiring (both engines) — where to add `value_area_state_{tf}`

**Nautilus** (`backend_nautilus/indicators/general/volume_profile_actor.py:165-185`, `on_trade_tick`):
- Calls `self._calc.update_trade(trade)` every tick (internal state always current).
- Throttled publish: `if sim_ts_ms - self._last_publish_ts_ms >= self._publish_interval_ms`
  (250ms sim-time) → `all_ind = self._calc.get_indicators(); for key, val in all_ind.items(): self._registry.set(key, val)`.
- **Generic loop over dict** — any new key added inside `get_indicators()` is auto-published.
  No extra wiring needed on the actor side.

**Legacy** (`backend/indicators/general/module.py`):
- `process_trade_sync` calls `self.volume_profile.update_trade(trade)` (line 443), then throttles
  by **sim-time** (`self._last_trade_ts_s` in backtest, `time.monotonic()` in live) via
  `TRADE_PUBLISH_THROTTLE_S` (lines 465-472) — symmetric pattern to Nautilus's 250ms throttle.
- After throttle gate: `vp_data = self.volume_profile.get_indicators(); for name, value in vp_data.items(): self._set(name, value)` (lines 502-504).
- Same generic-dict-loop wiring appears again in `_run_daily_close_followups` (lines 731-733).
- **Conclusion**: adding `value_area_state_{tf}` inside `VolumeProfileCalculator.get_indicators()`
  (both `backend/indicators/general/volume_profile.py` and
  `backend_nautilus/indicators/general/volume_profile.py`, near lines 843-887) is sufficient —
  zero changes to `module.py` or `volume_profile_actor.py`. Pure "add key to returned dict",
  mirroring `vpoc_{tf}_position` / `vah_{tf}_position` / `val_{tf}_position` via `self._position(price, level)`.

**Exact TFs `get_indicators()` emits VPOC/VAH/VAL for** (`volume_profile.py:842-886`):
- Trade-based: `4h`, `1D`, `1W` (loop `for tf in ("4h","1D","1W")`, guarded by `if vp:` after `calc.compute()`).
- Kline-based: `1M`, `6M`, `1Y` (loop `for tf in ("1M","6M","1Y")`, guarded by `if vp:` after `calc.get_current()`).
- `value_area_state_{tf}` MUST be emitted for exactly these 6 TFs, inside the same two loops
  (reuse `vp["vah"]`/`vp["val"]` already in scope — do NOT re-call `detect_breakout()`, which
  would duplicate the `_trade_calcs`/`_kline_calcs` lookup already done).

### 2. Catalog description mechanism

`backend/generator/llm_designer/indicator_catalog.py`:
- `build_allowed_catalog_from_registry()` (line 256) builds `entries` per module.
- Per-key description resolution: `meta.get("desc") or meta.get("description") or f"Indicador {key} del módulo {mod_name}"`
  (lines 367/436/502/571). This ALWAYS returns non-empty (generic filler), so the
  registry-sourced description is essentially never empty.
- `serialize_catalog_for_prompt()` (line 451/626) has a semantic-catalog fallback:
  `if not ind_desc: ind_desc = entry.get("semantic_description", ...)`. **Because `ind_desc` is
  never empty, this fallback never fires** — the rich `semantic_description` from
  `semantic_catalog.yaml` is NOT injected as primary description text. Only `family=`/`horizon=`/`role=`
  tags surface.
- `cvd_divergence_{tf}` and `delta_accum_24bars_{tf}` are ALREADY fully documented in
  `semantic_catalog.yaml` (rich `semantic_description`, family/horizon/role_hint). The gap is
  entirely surfacing (the precedence bug), not authoring.
- No entry yet exists for `value_area_state_{tf}` — a NEW `semantic_catalog.yaml` block is needed.

### 3. Parity / determinism test patterns

- **Cross-engine parity**: `backend_nautilus/tests/test_volume_profile_cross_engine_parity.py` feeds
  identical synthetic trades into BOTH `VolumeProfileCalculator` implementations (hand-maintained
  duplicates) and asserts a `_CORE_KEYS` list is byte-identical. Extend `_CORE_KEYS` with
  `value_area_state_4h`/`value_area_state_1D` (the TFs the 320-tick fixture covers) — it is a pure
  function of already-asserted `vah`/`val`/price, so it inherits their determinism guarantee.
- **Determinism gate**: `backend/tests/test_backtest_determinism.py` — new keys via existing
  `get_indicators()` dicts are auto-covered; no new determinism test file, just confirm green.
- `test_volume_profile_parity.py` (actor vs calculator) is the sibling to also check/extend.

### 4. YAML v2.0 schema, `enabled` handling, template

- Best mirror: `backend/signals/strategies/institutional_divergence_long.yaml` (`enabled: false`,
  full v2.0 structure). Use its shape as skeleton for `cvd_divergence_reversal_long.yaml`, swapping
  in `cvd_divergence_{tf} == "BULLISH"` core trigger + `cvd_divergence_{tf}_strength == "strong"`
  + freshness gate `cvd_divergence_{tf}_bars_ago <= 2`.
- `enabled`: parsed in `strategy_loader.py:179`; `enabled: false` YAMLs load/parse but are filtered
  OUT of live evaluation (`engine.py:246,427`). Correct mechanism for a doc-only reference YAML.
- Hand-written YAMLs bypass RA01/archetype (Generator-only); self-check R01 (no horizon mixing)
  and R02 (no same-family redundancy at same TF — cvd_divergence is `orderflow_reversal`).

### 5. Flicker / determinism risk for a per-tick STATE key

- `_position()` (sibling for `vpoc_{tf}_position` etc.) is a pure function of `(price, level)`
  with no wall-clock — precedent that already flickers on every tick without being a fidelity
  problem, because both engines throttle-publish at the SAME sim-time cadence.
  `value_area_state_{tf}` follows the identical pattern: pure fn of `(price, vp["vah"], vp["val"])`,
  computed inside the throttled publish cycle, zero `_now_ms()`/wall-clock coupling.
- Contrast: `cvd_divergence_{tf}` is published at **bar-close only**. `value_area_state_{tf}` is
  **per-trade intrabar state** and WILL flicker within a bar as price crosses VAH/VAL. By-design
  (mirrors `_position`), fidelity-safe, but MUST be documented so nobody assumes bar-stability.

## Approaches

1. **Inline the comparison reusing the `vp` dict in the two `get_indicators()` loops** (RECOMMENDED).
   Perf-neutral, byte-identical across engines by construction, inherits determinism guarantees.
   Cons: `detect_breakout()` becomes dead unless removed/repointed.
2. Call `detect_breakout(price, tf)` as-is — re-does its own `compute()`/`get_current()`, a second
   compute per tick per TF; wasteful and risks drift if not idempotent.
3. Do nothing — does not close the gap.

## Recommendation

**Approach 1.** Inline BULLISH/BEARISH/None comparison in the trade-based and kline-based loops in
BOTH `volume_profile.py` files, reusing the already-fetched `vp` dict. Retire or repoint
`detect_breakout()` (verify no external callers first — design decision). For `cvd_divergence` and
`delta_accum`, no code wiring is needed: they are already computed, published, and documented — the
reference YAML proves consumability and the catalog precedence fix surfaces the authored prose.

## Ready for Proposal: Yes

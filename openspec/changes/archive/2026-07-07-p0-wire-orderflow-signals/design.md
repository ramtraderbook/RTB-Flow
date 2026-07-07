# Design: Wire Order-Flow Signals to Their Consumers (P0)

## Technical Approach

Pure wiring/plumbing. Three independent, additive edits: (1) publish
`value_area_state_{tf}` by inlining a pure comparison into the two existing
`get_indicators()` loops of BOTH `volume_profile.py` files, reusing the
already-fetched `vp` dict; (2) fix catalog description precedence so authored
prose surfaces in the LLM prompt; (3) add a disabled reference YAML proving
`cvd_divergence_{tf}` is consumable. No new detection algorithms, no key renames.

## Architecture Decisions

| # | Decision | Choice | Rejected | Rationale |
|---|----------|--------|----------|-----------|
| A | `detect_breakout()` fate | **RETIRE (delete)** both defs; add private `_value_area_state(price, vah, val)` helper mirroring `_position()` | Repoint as wrapper; leave as-is | Grep proves ZERO call sites anywhere (only `def` lines in main tree + worktrees; no callers in backend/, backend_nautilus/, tests/, scripts/, frontend). Its logic is superseded by the inlined helper. Deleting removes ~27 dead lines/file and shrinks the drift surface between the two hand-maintained files. |
| B | Wiring point | Inline in BOTH loops of `get_indicators()`, after the `_position` block, inside the `if vp:` guard, for all 6 TFs | Call `detect_breakout()` per tick (double `compute()`) | Reuses `vp["vah"]/vp["val"]` already in scope → perf-neutral, byte-identical across engines, inherits the determinism/parity guarantees of the sibling `*_position` keys. |
| C | Cache impact | **Full Cribado rebuild REQUIRED** (deliberate code_hash bump) | Assume no rebuild | `_compute_hash_for_backend_nautilus()` (cache.py:283-334) MD5s the raw bytes of every `.py` in `backend_nautilus/indicators/general/` via `rglob`. Editing the Nautilus `volume_profile.py` changes code_hash → stale cache rejected. Legacy `backend/` file, `indicator_catalog.py`, and the YAML are NOT hashed → zero cache impact. |
| D | Catalog precedence | Drop generic filler at build time (`:502`, `:571`); apply a single unified final fallback in `serialize_catalog_for_prompt` | Add semantic block only | Yields `desc > semantic_description > filler` for both paths; classic (no `semantic_lookup`) behavior preserved exactly. |
| E | Reference YAML | `cvd_divergence_reversal_long.yaml`, `enabled: false`, 1h-centered | Enabled/live | Doc-only; `enabled:false` loads/parses but is filtered from evaluation. |

## Data Flow

    on_trade_tick → calc.update_trade() → [throttled sim-time publish]
        → get_indicators() {vpoc/vah/val + _position + value_area_state_{tf}}
        → registry.set() [generic dict loop, no actor change]

`value_area_state_{tf}` = pure fn of `(price, vp["vah"], vp["val"])`:
`ABOVE_VA` if price>vah, `BELOW_VA` if price<val, else `INSIDE_VA`.
Emitted only inside `if vp:` → absent (never `0.0`) on warmup, matching the
`vpoc_{tf}` precedent. Per-trade intrabar STATE (flickers as price crosses
VAH/VAL, like `_position`); NOT bar-stable like bar-close `cvd_divergence`.
Document this caveat for YAML authors. Helper returns `None` when `price==0`.

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/indicators/general/volume_profile.py` | Modify | Add `_value_area_state`; emit key in both loops; DELETE `detect_breakout`. **Bumps code_hash.** |
| `backend/indicators/general/volume_profile.py` | Modify | Same edits, byte-identical added lines. Same-PR requirement. |
| `backend/generator/llm_designer/indicator_catalog.py` | Modify | `:502`,`:571` → `meta.get("desc") or meta.get("description") or ""`; `:626-627` unify final fallback to `f"Indicador {name}"` for both paths. |
| `backend/signals/strategies/cvd_divergence_reversal_long.yaml` | Create | Disabled reference; ~90 lines. |
| `docs/.../semantic_catalog.yaml` | Modify | Add `value_area_state_{tf}` block (family/horizon/role + prose). |
| `backend_nautilus/tests/test_volume_profile_cross_engine_parity.py` | Modify | Extend `_CORE_KEYS` with `value_area_state_4h`, `value_area_state_1D`. |
| `backend/tests/test_catalog_precedence.py` | Create | Unit test for D. |

## Interfaces / Contracts

`value_area_state_{tf}` ∈ {`ABOVE_VA`, `BELOW_VA`, `INSIDE_VA`, absent} for
tf ∈ {4h, 1D, 1W (trade), 1M, 6M, 1Y (kline)}. Both engines emit identical keys.

**cvd key addressing gotcha (for apply phase):** `cvd_divergence_{tf}_strength`
and `_bars_ago` embed TF in the MIDDLE; the YAML resolver appends `timeframe` at
the END. Reference them by full literal name WITHOUT a `timeframe` field
(`indicator: "cvd_divergence_1h_strength"`). The plain `cvd_divergence` uses
`indicator: "cvd_divergence"` + `timeframe: "1h"`.

**Reference YAML shape** (mirrors `institutional_divergence_long.yaml`, v2.0):
`direction: LONG`, `primary_timeframe: 1h`, `enabled: false`.
required (AND): `cvd_divergence`@1h==`BULLISH`; `cvd_divergence_1h_strength`==`STRONG`
(freshness proxy, bars_ago≤2); `delta_current`@1h>0 (momentum, different family).
optional (min_required:1): `value_area_state_1D`==`BELOW_VA` (showcases new key);
`oi_longs_entering`@1h==true; `price_above_vwap_session`==true.
Plus `exit_conditions` + `stop_loss`/`take_profit` + `position_size`(convergence)
+ `exit_config`. R01 OK (trigger+confirm at 1h; optionals are context). R02 OK
(distinct families; strength is a qualifier of the same divergence, mirroring
institutional's dual `delta_ratio_24bars` use).

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Parity | `value_area_state_4h/1D` byte-identical legacy↔Nautilus | Extend `_CORE_KEYS`; inherits vah/val determinism |
| Actor | Key flows through publish | Check/extend `test_volume_profile_parity.py` key list |
| Determinism | New key stable across runs | `test_backtest_determinism.py` auto-covers dict keys — confirm green, no new file |
| Unit (catalog) | `desc > semantic_description > filler`, both `semantic_lookup` None & dict | New `test_catalog_precedence.py` |
| Loader | `enabled:false` YAML parses but excluded from eval | Assert loader parses + `engine.py:246,427` filters it |

## Migration / Rollout

**Cribado cache rebuild required** post-merge (`build_cache_nautilus.py`) — the
Nautilus `volume_profile.py` edit intentionally bumps code_hash; stale cache
self-rejects (fail-closed), no silent drift. No data migration. `git revert`
fully restores prior state.

## Size Forecast

~170-200 changed lines (YAML ~90 + tests ~60 + code ~40, minus ~54 deleted from
`detect_breakout`). **Under the 400-line budget → single PR.** 400-line risk: Low.

## Open Questions

- [ ] None blocking. Confirm `semantic_catalog.yaml` exact path during apply
  (exploration references it without a resolved location).

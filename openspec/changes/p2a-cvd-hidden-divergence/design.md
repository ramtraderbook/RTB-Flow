# Design: p2a-cvd-hidden-divergence (CVD HIDDEN divergence)

## Technical Approach

Add CVD HIDDEN (trend-continuation) divergence alongside REGULAR (reversal) divergence, additively. Both `cvd.py` files (`backend/indicators/orderflow/cvd.py` and `backend_nautilus/indicators/orderflow/cvd.py`) are **byte-identical today** — every code edit is applied identically to both. Extract the pivot scan into `_find_pivots()`, reuse it in the unchanged `check_divergence()` and a new sibling `check_divergence_hidden()`, publish 3 new flat keys per TF through each engine's existing publish path. Mirrors the P0/P1 additive-key precedent.

## Architecture Decisions

| Decision | Choice | Rejected | Rationale |
|----------|--------|----------|-----------|
| Pivot reuse | Extract `_find_pivots(prices) -> (min_indices, max_indices)`; both `check_divergence` + hidden call it | Duplicate scan in hidden; parametrize `check_divergence` with a mode flag | Single source of truth for pivots guarantees hidden uses the *same* pivots; mode-flag would touch regular's body (regression risk). Zero-risk because the two list comprehensions move verbatim. |
| Hidden method | New `check_divergence_hidden(timeframe) -> {divergence, bars_ago, strength}` (same shape) | Fold hidden into regular's return dict | Extend, never modify, regular's contract — existing consumers (YAML `cvd_divergence_reversal_long`, catalog) untouched. |
| Legacy wiring | Rely on existing dict-loop `for k,v in cvd_indicators.items(): self._set(...)` (`module.py:657-659`) | Explicit per-key set | Legacy auto-publishes whatever `get_all_indicators()` returns — **zero** extra legacy wiring. |
| Nautilus wiring | Add 3 named fields to `CVDSnapshot` + `on_bar` + `set_snapshot` | Generic dict-loop like VWAP/VP actors | CVD deliberately uses a typed snapshot; parity requires editing all 3 sites (the asymmetry vs legacy). |

## Data Flow

```
close_period → get_all_indicators(tf)
   ├─ check_divergence(tf)        ── _find_pivots(prices) ──┐  (regular, UNCHANGED)
   └─ check_divergence_hidden(tf) ──────────────────────────┘  (hidden, SAME pivots)
        │
  LEGACY: module.py dict-loop self._set(k,v,tf)      → registry (auto)
  NAUTILUS: CVDSnapshot(+3 fields) → set_snapshot()  → RegistryAdapter (explicit)
```

## Hidden logic (SAME pivot lists as regular)

- BULLISH (uptrend continuation): last two `min_indices` — `prices[i2] > prices[i1] and cvds[i2] < cvds[i1]` (price Higher Low + CVD Lower Low).
- BEARISH (downtrend continuation): last two `max_indices` — `prices[i2] < prices[i1] and cvds[i2] > cvds[i1]` (price Lower High + CVD Higher High).
- Contrast: regular is the reversal mirror (BULLISH = price LL + CVD HL; BEARISH = price HH + CVD LH).
- `bars_ago = len(last_10) - 1 - i2`; `strength = "STRONG" if bars_ago <= 2 else "WEAK"` — identical rule to regular.
- Warmup `len(bars) < 10` → `{divergence: None, bars_ago: 0, strength: None}` (same guard). Insufficient pivots (`< 2`) → `None` direction/strength, `bars_ago` sentinel `0`.

## File Changes

| File | Action | Lines (evidence) | Change |
|------|--------|------|--------|
| `backend/indicators/orderflow/cvd.py` | Modify | pivots at :70-74; hidden after :97; keys at :211-213 | Add `_find_pivots()`, call in `check_divergence` (:70-74 → helper), add `check_divergence_hidden()`, add 3 keys in `get_all_indicators()` |
| `backend_nautilus/indicators/orderflow/cvd.py` | Modify | :73-77 / :100 / :214-216 | **Identical** edit (files are byte-for-byte mirrors) |
| `backend/indicators/orderflow/module.py` | None | :657-659 | Dict-loop auto-publishes new keys — verify only, no edit |
| `backend_nautilus/indicators/orderflow/cvd_actor.py` | Modify | `CVDSnapshot.__new__` :173-199; `on_bar` :411-424 | +3 params + 3 `instance.*` + 3 `on_bar` kwargs from `all_ind[f"cvd_divergence_hidden_{tf}..."]` |
| `backend_nautilus/registry/adapter.py` | Modify | :20-35 | +3 `self._store[...] = snapshot.*` lines; docstring "8"→"11 keys" |
| `backend/llm/semantic_catalog.yaml` | Modify | :783-1087 (all 5 TF blocks) | Add hidden family entries mirroring regular, `requires_context: [cvd_{tf}]` |
| `backend/signals/strategies/p2_cvd_hidden_divergence_reference.yaml` | Create | — | Disabled reference YAML (`enabled: false`, "not tuned/backtested") |

## New keys (per TF, both engines identical)

`cvd_divergence_hidden_{tf}` (BULLISH/BEARISH/None), `cvd_divergence_hidden_{tf}_bars_ago` (int, 0 sentinel), `cvd_divergence_hidden_{tf}_strength` (STRONG/WEAK/None).

## TF coverage

Regular `cvd_divergence` publishes and is cataloged for **all 5 TFs: 5m, 15m, 1h, 4h, 1D** (verified `semantic_catalog.yaml:783,851,919,987,1055`; Nautilus actor subscribes `list(TIMEFRAMES.keys())`). Hidden mirrors the **identical** set — keys AND catalog, all 5 TFs. TF coverage is LOCKED, not trimmed.

## Warmup / sim-time

`None` (never `0.0`/bogus direction) on `< 10` bars or `< 2` pivots. Divergence path reads only the bar-close `_history` deque — no `time.monotonic()`/`datetime.now()`; sim-time driven by `close_period(period_start)`. No new `MissingSimTimeError` surface.

## Testing Strategy

| Layer | Test | Approach |
|-------|------|----------|
| Regression | Regular divergence byte-identical pre/post refactor | Capture `check_divergence()` output on existing fixtures before extract; assert equal after. Both engines. |
| Unit | Hidden BULLISH/BEARISH | Synthetic pivot fixtures where regular returns `None` (price HL+CVD LL) — proves independence |
| Unit | strength / bars_ago | Fixtures with `bars_ago<=2` (STRONG) and `>2` (WEAK); `None` on warmup/insufficient pivots |
| Parity | Cross-engine | Extend `test_cvd_parity.py` — assert legacy `get_all_indicators` keys == Nautilus `RegistryAdapter._store` keys+values, including 3 new keys × 5 TFs (presence + equality) |
| Determinism | Existing suite stays green | `test_backtest_determinism.py` — no wall-clock leak |

## Migration / Rollout

Additive-only; revert branch to roll back (regular keys never touched). **Cribado cache rebuild required post-merge** — editing `backend_nautilus/.../cvd.py` + `cvd_actor.py` changes `code_hash`; run `scripts/build_cache_nautilus.py` before trusting screening runs referencing new keys (`docs/NAUTILUS_BACKTESTER_USAGE.md:619-623`).

## Size / Open Questions

- **Size**: est ~350-420 changed lines (both engines + CVDSnapshot wiring tax + full parity suite + all-5-TF catalog). If all-5-TF catalog + tests exceed 400, declare **`size:exception`** explicitly — do NOT trim TF coverage (locked to mirror regular).
- Regular + hidden published independently; YAML consuming both is intentional (feeds p2b confluence, out of scope here).
- Confluence booleans / profile-shape are **out of scope** (p2b/p2c).

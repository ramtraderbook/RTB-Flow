# ADR-0013 — `sweep_follow_through_{tf}`: lagging follow-through descriptor for sweeps

**Status**: ACCEPTED / SHIPPED
**Scope**: Nautilus engine only (`backend_nautilus/`). New registry keys. NOT a change to any existing `sweep_*` value.

## Context

The OF1 audit identified "did the sweep lead anywhere?" as the single most predictive companion to `sweep_detected`. The follow-through of a sweep at bar T is only knowable at bar T+K — the exact lookahead bug class fixed twice in the pre-cache audit (GeneralAccumulators future-kline seed, absorption seed). This signal is therefore designed explicitly as a **LAGGING descriptor of an already-resolved sweep**, never a forward peek.

## 1. Semantics

For each TF in `("5m", "15m", "1h")` (same set as `SWEEP_SNAPSHOT_HISTORY` / the bars `SweepActor` already subscribes):

```
sweep_follow_through_{tf} = sign · (close[T+K] − close[T]) / close[T] · 100
```

- **T** = the bar (of that TF) during which the sweep was registered (`_register_sweep`). A sweep with `ts_ms ≤ bar_close_ts` belongs to that bar.
- **K = 3 closed bars, fixed across TFs.** The horizon scales naturally with the TF (15 min on 5m, 45 min on 15m, 3 h on 1h) — matching how a scalper vs intraday trader would judge continuation. No per-TF table to tune; revisit only with empirical evidence.
- **Price = bar close.** Reference is `close[T]` (origin bar close), NOT the sweep's intrabar trade price. Rationale: measures pure post-bar drift (the intra-origin-bar move partly IS the sweep), and both endpoints are bar-close values — reproducible identically in live, Replay and Cribado snapshots. *Rejected*: sweep last-trade price as reference (couples to tick microstructure, mixes the sweep's own impulse into its "follow-through").
- **Sign**: `sign = +1` for BUY sweeps, `−1` for SELL sweeps. **Positive = price continued in the sweep's direction** (genuine follow-through); negative = faded/absorbed.
- **Normalization = percent-of-price.** *Rejected*: ATR-normalization — `atr_{tf}` lives in `TechnicalIndicatorsActor` (different actor, 42-bar convergence gate, long `None` stretches), so consuming it would create cross-actor registry read-ordering coupling and warmup coupling inside an indicator calculator — a determinism hazard for zero gain. Pct-of-price is fully regime-independent for the question asked ("did price follow through?") across the 516-day cache's $30k↔$110k range. Strategies wanting volatility scaling can combine with `atr_{tf}` in YAML.
- **Type/range**: `float | None`. Signed percent; theoretically unbounded, practically within roughly ±2 % on 5m/K=3 (wider on 1h). No clamping.

## 2. Causality mechanism (no lookahead)

All state lives inside `SweepDetector` (single code path — identical live/backtest, zero `if backtest` branches, all timing from sim-time already injected by the actor):

- **Candidate capture (O(1))**: `_register_sweep` additionally updates, per TF, a `_ft_candidate[tf]` = best-score sweep since the last bar close of that TF (`{direction, score}`).
- **New method** `on_bar_close_ft(tf, close_price, now_ts_s)` — called by `SweepActor.on_bar` (which must start passing `float(bar.close)`); raises `MissingSimTimeError` on `now_ts_s=None` (same contract as `snapshot_window`). Order of operations at each TF bar close:
  1. **Resolve**: decrement `bars_remaining` on each entry of `_ft_pending[tf]` (a deque, max K entries — one per origin bar). Any entry reaching 0 resolves: `value = sign·(close − ref_close)/ref_close·100`; store into `_ft_last[tf]`. **Invariant**: since step 2 (Enroll) admits at most ONE new pending entry per bar close (per TF), and every pending entry is enrolled with the same `bars_remaining=K`, at most ONE entry can reach `bars_remaining=0` at any given close — i.e. at most one resolution per close per TF in practice. The resolve loop iterates in chronological (FIFO) order for the (never-exercised-in-practice) case of multiple simultaneous resolutions — harmless dead generality kept as a defensive fallback, not a load-bearing behavior.
  2. **Enroll**: if `_ft_candidate[tf]` is set, push `{direction, ref_close=close_price, bars_remaining=K}` into `_ft_pending[tf]`, clear the candidate. Note enrollment uses THIS close as `ref_close` — the sweep's origin bar close.
- **Publication**: `get_all_indicators()` returns `sweep_follow_through_{tf} = _ft_last[tf]` (three new flat keys). The actor's existing 250 ms tick-throttled publish and bar-close publish re-emit the **held** value; the value can only CHANGE at a bar close, in step 1, from data ≤ that close.
- **Between resolutions: hold last resolved value** (no decay, no expiry). *Rejected*: `None`-out after N bars (flickery for YAML conditions) and time-decay (embeds policy into a descriptor; freshness is the Signal Engine's job). `None` until the first resolution ever (and after any restart).

**Bar-by-bar trace (5m, K=3)** — sweep (BUY) fires at 10:03:12:

| Bar close | Action | Published value |
|---|---|---|
| 10:05 (T) | enroll {BUY, ref=C_T, remaining=3} | previous resolved value or None — NOT this sweep |
| 10:10 (T+1) | remaining→2 | unchanged |
| 10:15 (T+2) | remaining→1 | unchanged |
| 10:20 (T+3) | resolve: `+(C_{T+3}−C_T)/C_T·100` | new value, from 10:20 onward |

A cache snapshot or live read at any time < 10:20 close contains zero information about this sweep's outcome. The value visible at bar T always describes a sweep from bar ≤ T−K. Deterministic: pure function of the aggTrade/bar stream.

## 3. Edge cases

- **Multiple sweeps in one origin bar** (incl. opposite directions): best-score sweep wins the bar; one pending entry per origin bar. *Rejected*: enrolling all (unbounded per-bar state, and two opposite same-bar sweeps mostly cancel semantically anyway).
- **New sweep before previous resolved**: both pending (overlapping windows, ≤ K concurrent entries), each resolves independently at its own T+K. In practice, because at most one entry is enrolled per bar close (see §2 invariant), no two entries ever share the same `bars_remaining` value at the same close, so at most one resolves per close — the "publication shows the most recently resolved" phrasing describes the (dead) multi-resolution branch, not the actual runtime path.
- **Series start / warmup**: `None` until the first sweep's window closes. No seed — this signal is not seedable from klines (needs the tick-detected sweep), same as `sweep_detected`.
- **Resets**: `SweepActor` inherits `Actor` directly — no daily/session reset, matching all other sweep state. Live restart loses pending state → `None` until first post-restart resolution (identical to `sweep_detected` behavior).

## 4. Emission

- **Keys**: `sweep_follow_through_5m`, `sweep_follow_through_15m`, `sweep_follow_through_1h` — added to `SweepDetector.get_all_indicators()` (actor key count 32 → 35; they ride the existing publish loop and `SweepSnapshot`).
- **Contract**: `float | None`; `None` = not yet resolved (warmup/restart), never `0.0` as a placeholder.
- **Availability site**: `backend_nautilus/backtest/indicator_availability.py` — add prefix `sweep_follow_through_` to `_ORDERFLOW_TRADE_ONLY_PREFIXES` AND `_ORDERFLOW_TRADE_AWARE_UNLOCKED` (mirrors `sweep_detected`: needs the tick stream; unlocked in trade-aware replay/cache builds).
- **Tier**: CANONICAL, Módulo 3.1 (same row family as `sweep_*` in `docs/BACKTEST_INDICATOR_TIERS.md`). Cribado-safe: the value is bar-close-driven and causal, so 5m cache snapshots carry it faithfully.
- **Legacy divergence (justified)**: the Legacy mirror (`backend/indicators/orderflow/sweep.py`) has NO follow-through notion. Per ADR-0010 the Legacy engine is in retirement and new indicators are Nautilus-first; not ported. Consequence (known, accepted): not visible on the live UI until the pending live-feed migration to Nautilus.

## 5. Implementation checklist (sdd-apply)

| File | Change |
|---|---|
| `backend_nautilus/indicators/orderflow/sweep.py` | Constants `SWEEP_FT_K = 3`, `SWEEP_FT_TFS = ("5m","15m","1h")`; state `_ft_candidate`, `_ft_pending` (deque maxlen=K per TF), `_ft_last`; hook in `_register_sweep`; new `on_bar_close_ft(tf, close_price, now_ts_s)` with `MissingSimTimeError` guard; 3 new keys in `get_all_indicators()` |
| `backend_nautilus/indicators/orderflow/sweep_actor.py` | `on_bar`: call `self._calc.on_bar_close_ft(tf, float(bar.close), sim_ts_s)` BEFORE the bar-close `get_all_indicators()`/publish; update docstring (35 keys) |
| `backend_nautilus/backtest/indicator_availability.py` | Add `sweep_follow_through_` to the two frozensets above |
| `docs/BACKTEST_INDICATOR_TIERS.md` | Add row + None contract note |
| `manual/INDICATOR_MODULES_3X.md` | Addendum in the Sweep section (formula, K, causality note) |
| LLM Generator semantic catalog | Add key so YAMLs can reference it (follow `docs/SEMANTIC_CATALOG.md` pattern) |
| `backend_nautilus/tests/test_sweep_follow_through.py` (new) | Tests below |

**Required tests**:
1. **Anti-lookahead (mandatory)**: synthetic ticks form a sweep in bar T; assert registry value / `SweepSnapshot.indicators` at closes T, T+1, T+2 is `None` (or the prior resolved value) and does NOT reflect this sweep; at T+3 equals the hand-computed formula exactly.
2. **Causality/determinism**: two identical replays of the same synthetic stream → bit-identical published sequences for the 3 keys.
3. **Sign convention**: SELL sweep + falling closes → positive; BUY sweep + falling closes → negative.
4. **Best-score wins** within one origin bar (incl. opposite directions).
5. **Overlapping windows** resolve independently, FIFO, latest wins publication.
6. **Wall-clock guard**: `on_bar_close_ft(..., now_ts_s=None)` raises `MissingSimTimeError` (parity with existing leak tests).
7. **Availability classification** test update (vectorized blocked / trade-aware unlocked).
8. Existing gates must stay green: `test_sweep_parity` (old-path harness untouched — new keys are additive), determinism gates.

## 6. Blast radius / non-goals

- **No depth/L2**: consumes only aggTrade-derived sweeps + bar closes already subscribed. Nothing from Módulo 3.2.
- **No change to existing `sweep_*` values**: purely additive keys; detection, debounce, windows, percentiles untouched.
- **Backtest-only semantics? No** — same code runs live; live simply resolves in real time.
- **Cache impact**: new published keys ⇒ `code_hash` bump ⇒ **Cribado cache rebuild required** (`scripts/build_cache_nautilus.py`).
- **Non-goals**: per-TF K tuning, ATR normalization, intrabar (tick-level) follow-through, legacy port, frontend panel.

## Open questions

- None blocking. K=3 is a default to be validated empirically once the signal exists in the cache (cheap to change; changing K also bumps `code_hash`).

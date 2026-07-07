# Exploration — p1b-vwap-events (VWAP EVENTS half of P1)

> This is the VWAP-relevant subset of the SHARED P1 exploration
> (engram `sdd/p1-vwap-vp-state-signals/explore`, obs #2754), which covered
> both p1a (VP enrichment — already shipped) and p1b (VWAP events — this change).
> The VP-enrichment findings live in the p1a archive; only the VWAP portions are
> reproduced here as the source material for this proposal.

## Current State — VWAP calculators

Two calculator classes, **confusingly named opposite to their file purpose** (naming
landmine — be exact per file:class in every downstream artifact):

- **`vwap.py` → class `VWAPMultiPeriod`** = SESSION + 1m/6m/1y (kline-based long horizons).
  `get_indicators()` at `vwap.py:187-228` (legacy) / mirrored in
  `backend_nautilus/indicators/general/vwap.py`. Publishes `vwap_session`,
  `vwap_session_1sd_upper/lower`, `vwap_session_2sd_upper/lower`,
  `vwap_session_position` ("ABOVE"/"BELOW"), plus `_tap` bools for session + each SD band.
- **`vwap_multiperiod.py` → class `MultiPeriodVWAPCalculator`** = WEEKLY/MONTHLY
  (trade-accumulated, calendar-reset) + SEMIANNUAL/ANNUAL (kline-based).
  `get_indicators()` at `vwap_multiperiod.py:522-632` (legacy), `:604-721` (nautilus).
  Publishes `vwap_{period}_position` ("ABOVE"/"BELOW"), `_dev` (pct), SD bands, `_tap` bools.

### No VWAP value-history buffer exists anywhere
Every period stores only the CURRENT vwap float (`self.vwap_weekly`, `self._session_pv`/`_session_v`).
There is NO deque of past VWAP snapshots. `vwap_{period}_slope` needs a NEW ring buffer
(`deque(maxlen=N+1)` of `(now_s, vwap_value)`), sampled at the SAME throttled-publish cadence
as `get_indicators()` (inside the calculator, not the actor). MUST key off sim-time
(`_last_ts_s`, already wired for taps at `vwap.py:78/191-192`,
`vwap_multiperiod.py:108/624`), NEVER wall-clock.

### 1sd/2sd bands ARE already computed for every period
session `_sd_session()`; weekly/monthly `_calc_trade_sd()`; semiannual/annual
`_calc_deque_with_sd()`. `vwap_{period}_stretch` is a PURE categorization of
`(price, vwap, sd)` already in scope in `get_indicators()` — zero new state (P0-shaped).

## Tap/cooldown pattern (sim-time)
`_VwapTapTracker` (`vwap.py:14-48`, `vwap_multiperiod.py:24-58`): `register_cooldown(key, cooldown_s)`,
`check_tap(key, price, level, tolerance, now_s) -> bool`, `is_active(key, now_s) -> bool`.
Both timestamps are sim-time (`now_s` from `_last_ts_s`), never wall-clock — explicit FIDELITY
comments at `vwap_multiperiod.py:530-535`. Nautilus mirror raises `MissingSimTimeError`
(`backend_nautilus/indicators/errors.py`) instead of `datetime.now()` fallback
(`vwap_multiperiod.py:396-408, :617-623`) — STRICTER fail-loud posture; P1 code MUST follow it.

## Reclaim is NOT a tap
A tap = "price touched a level" (proximity + tolerance). Reclaim = "price crossed a level and
is now sustained on the other side" — needs a STATE MACHINE, not a tolerance+cooldown tracker.
Closest precedent: `_BreakoutTracker` in `backend_nautilus/indicators/general/price_levels.py:56-88`
(Enum state machine NONE/PENDING/FALSE_BREAKOUT_PENDING, bar-close confirmation, flags consumed
once then reset). The right model for `vwap_{period}_reclaim`: track previous ABOVE/BELOW
position (already computed as `vwap_{period}_position`), detect BELOW→ABOVE (long reclaim) or
ABOVE→BELOW (short reclaim), gate re-firing with a cooldown reusing `_VwapTapTracker`
cooldown-bookkeeping keyed on the transition event (not a price/level distance check).

## Both-engine parity
`backend/indicators/general/vwap.py` ↔ `backend_nautilus/indicators/general/vwap.py` and
`vwap_multiperiod.py` ↔ its Nautilus mirror are hand-maintained byte-identical duplicates
(only intentional divergence: Nautilus `MissingSimTimeError` vs Legacy `datetime.now()` fallback).
Any new key added inside a calculator's `get_indicators()` dict is auto-published by the
actor's generic `for key, val in all_ind.items(): registry.set(key, val)` loop (250ms sim-time
throttle) — ZERO actor-side wiring needed. Legacy `module.py` does the equivalent dict-loop
publish (`TRADE_PUBLISH_THROTTLE_S = 0.25`).

## Warmup / None discipline (CRITICAL)
- Pre-existing INCONSISTENCY: `vwap_session_1sd_upper/_lower` return `0.0` (not `None`) on
  warmup (`vwap.py:218-221`, `if vwap_session > 0 else 0.0`). This is a PRE-EXISTING 0.0-on-warmup
  bug. New p1b keys MUST NOT copy it — they MUST return `None` (never `0.0`, never `False`) on
  warmup. Fixing the pre-existing band bug is OPTIONAL / out-of-scope unless trivial in a path we touch.
- `_stretch` → `None` until `sd > 0` (mirrors the None-correct `_deviation()` at
  `vwap_multiperiod.py:626-631/537-542`).
- `_slope` → `None` until the history buffer has ≥ N+1 samples.
- `_reclaim` → `None` (NOT `False`) until ≥ 2 position observations exist — cannot detect a
  transition from a single sample; MUST NOT false-fire on the first observation (no prior side).

## Catalog (Generator visibility)
`backend/llm/semantic_catalog.yaml` has a `vwap_position` family (`price_vs_vwap_session_pct`,
`vwap_session_tap`, SD band entries ~line 8515-8670). New keys extend this SAME family with
`name`/`horizon`/`family`/`role_hint`/`data_type`/`semantic_description`/`interpretation` blocks.
`indicator_catalog.py`'s precedence bug was already fixed by P0. A reference/disabled YAML
strategy (P0 precedent `cvd_divergence_reversal_long.yaml`, `enabled: false`) consuming at least
one new STATE key (e.g. `vwap_weekly_reclaim`) is recommended to prove consumability.

## Cribado cache implication
Touching `backend_nautilus/indicators/general/{vwap,vwap_multiperiod}.py` changes `code_hash`
(`docs/NAUTILUS_BACKTESTER_USAGE.md:620`). Any Cribado cache built before this change MUST be
rebuilt (`scripts/build_cache_nautilus.py`) before trusting screening runs that reference the
new keys. Documented follow-up, not a blocker.

## Estimated size (VWAP events half)
Exploration estimated VWAP reclaim/stretch/slope ≈ 150-220 lines across 4 calculator files
(buffer + state machine + 3 keys × period-groups × 2 engines) + ~80-120 lines of tests
(fidelity/parity/warmup) ≈ **250-340 lines**. Catalog + reference YAML may push it toward the
400-line review budget (as p1a did) — flag if it exceeds.

## Open design questions (surfaced for proposal)
- Reclaim vs stretch firing in the SAME tick: can both fire simultaneously (price reclaims VWAP
  AND immediately stretches past 1SD)? Is that acceptable for a YAML that ANDs both?
- `_reclaim` shape: bool vs directional categorical ("LONG_RECLAIM"/"SHORT_RECLAIM"/None).
- Cooldown duration per period (session vs weekly vs monthly).
- `_slope` flat-band deadzone threshold + N default (N=3).

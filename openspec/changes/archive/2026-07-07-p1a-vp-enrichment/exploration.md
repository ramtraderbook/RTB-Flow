# Exploration: p1a-vp-enrichment (Volume Profile enrichment)

> This is the VP-relevant slice of the shared P1 exploration
> (`sdd/p1-vwap-vp-state-signals/explore`, Engram #2754). VWAP events
> (reclaim/stretch/slope) are DEFERRED to change `p1b-vwap-events` and are
> intentionally omitted here. Investigated in the isolated worktree
> `C:/Users/ramir/p1wt` (branch `feat/p1a-vp-enrichment`, based on
> origin/master with P0 merged).

## Current State — Volume Profile

**Files (hand-maintained byte-identical mirrors):**
- `backend/indicators/general/volume_profile.py`
- `backend_nautilus/indicators/general/volume_profile.py`
  (identical logic; only intentional divergence is import paths, e.g.
  `backend.utils.logger` vs a Nautilus-local logger).

**Histogram data structure (the raw material for HVN/LVN):**
- `_VPCalculator._profile: dict[float, dict]` — a `defaultdict` keyed by
  `$10`-bucketed price → `{vol, buy, sell}`. Raw histogram for the
  trade-based TFs (`4h/1D/1W`).
- `_KlineVPCalculator._profile` — equivalent histogram for the kline-based
  TFs (`1M/6M/1Y`).
- Inside `compute()`/`_compute()` the code already builds
  `sorted_levels = sorted(self._profile.items())` — ordered
  `(price_bucket, vol)` pairs. Local maxima over this list = HVN candidates;
  local minima = LVN candidates. **No HVN/LVN detection exists today.**

**vpoc/vah/val already computed:**
- `compute()`/`_compute()` return vpoc/vah/val (lines ~208-214, ~338-343),
  re-exposed per-TF in `get_indicators()` (lines ~838-924) for exactly 6 TFs:
  `4h`, `1D`, `1W` (trade-based) + `1M`, `6M`, `1Y` (kline-based).
- `price_vs_vpoc_{tf}_pct` / `price_vs_vah_{tf}_pct` are pure
  `(price - level)/level*100` — the SAME shape as the existing `pct_diff()`
  helper in `vwap.py:194-198` (used for `price_vs_vwap_{period}_pct`). This is
  a direct precedent to copy, not a new algorithm to invent.

**Nearest-to-price selection precedent:**
- `NakedVPOCTracker.get_nearest()` (volume_profile.py:505) already uses the
  `min(..., key=lambda v: abs(price - v))` idiom — reuse it for
  `hvn_nearest_{tf}` / `lvn_nearest_{tf}`.

## Warmup / None discipline

- `get_indicators()` guards every per-TF block with `if vp:` (lines ~852,
  ~882). This is the existing "return None on warmup" mechanism: a key is
  simply ABSENT from the dict (NOT defaulted to `0.0`) when the profile has
  not computed yet. New keys MUST live inside the SAME `if vp:` guard, not add
  their own None-check, to stay byte-identical to the P0-established warmup
  convention.
- For `hvn_nearest_{tf}` / `lvn_nearest_{tf}`, return `None` when no HVN/LVN
  candidate is found (flat profile, single bin) — NEVER a sentinel price,
  NEVER `0.0`.
- Pre-existing landmine (do NOT replicate): VWAP bands return `0.0` on warmup
  (`vwap.py:218-221`), which contradicts the "None never 0.0" rule. This is a
  VWAP-module bug and is out of scope here; VP enrichment follows the correct
  `if vp:`-absent convention.

## Both-engine parity & auto-publish

- Nautilus actor `volume_profile_actor.py` wiring: `on_trade_tick()` calls
  `self._calc.update_trade(...)`, then on a 250ms sim-time throttle gate calls
  `all_ind = self._calc.get_indicators(); for key, val in all_ind.items():
  self._registry.set(key, val)`. **Any new key added inside the calculator's
  `get_indicators()` dict is auto-published — zero actor-side wiring needed.**
  Legacy side: `backend/indicators/general/module.py` does the equivalent
  generic-dict-loop publish (`TRADE_PUBLISH_THROTTLE_S = 0.25`, module.py:28).
- Cross-engine parity is locked by `_CORE_KEYS` in
  `backend_nautilus/tests/test_volume_profile_cross_engine_parity.py` — new
  keys must extend it in the same PR.

## Catalog (Generator visibility)

- `backend/llm/semantic_catalog.yaml` already has a `volume_profile` family
  (`vpoc_4h`, `vpoc_4h_position`, `vpoc_4h_tap` around line 8672-8691). New
  keys extend this SAME family with `name`/`horizon`/`family`/`role_hint`/
  `data_type`/`semantic_description`/`interpretation` blocks matching the
  existing YAML shape. P0 already fixed the description-precedence bug in
  `indicator_catalog.py` (`desc > semantic_description > "(sin descripción)"`),
  so P1a catalog entries surface correctly without further catalog-code changes.

## Cribado cache implication

- Touching `backend_nautilus/indicators/general/volume_profile.py` changes the
  actor `code_hash` (`docs/NAUTILUS_BACKTESTER_USAGE.md:620`), invalidating any
  native Cribado cache. Any cache built before this change MUST be rebuilt
  (`scripts/build_cache_nautilus.py`) before Cribado screening runs referencing
  the new keys can be trusted. Documented follow-up, not a blocker.

## Scope decision (from shared exploration, Approach 1)

The shared exploration recommended splitting P1 into two changes. `p1a` (VP
enrichment) is P0-shaped, near-zero new state: reuse an already-computed
histogram/vpoc/vah/val, add pure derived fields inside the existing `if vp:`
guard. `p1b` (VWAP events: reclaim state machine + slope ring buffer + stretch)
carries genuinely new bounded state and higher review risk — deferred to a
separate change. Estimated VP enrichment size: ~60-90 lines across 2 files ×
implementation + ~60-80 lines tests + ~40-60 lines catalog/docs =
**~130-170 changed lines**, comfortably under the 400-line review budget.

## Risks (VP-specific)

- **Cross-engine drift** — two hand-maintained `volume_profile.py`. Mitigation:
  edit both + extend `_CORE_KEYS` parity test in the same PR.
- **HVN/LVN noise** — flat/near-empty bins produce spurious local extrema.
  Mitigation: a minimum-volume threshold before a bin qualifies as HVN;
  design-phase decision on the exact threshold.
- **Cribado cache invalidation** — `code_hash` drift; rebuild required
  post-merge.

## Ready for Proposal: Yes.

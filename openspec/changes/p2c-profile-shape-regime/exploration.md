# Exploration — p2c-profile-shape-regime

> Profile-shape slice of the shared P2 exploration (engram `sdd/p2-orderflow-context/explore`, #2767).
> Change 3 of 3 of the P2 split. p2a (cvd-hidden-divergence) + p2b (cvd-divergence-confluence) already SHIPPED.
> Worktree: `C:/Users/ramir/p2cwt` (branch `feat/p2c-profile-shape-regime`, based on origin/master with P0+P1+p2a+p2b merged).

## Histogram structure (reusable scaffolding)

`_VPCalculator._profile: dict[float, {"vol","buy","sell"}]` keyed by `$10`-bucketed price
(`_bucket()`, `TICK_SIZE=10.0`, `volume_profile.py:57-59`). `compute()` derives `vpoc_price`
(max-vol bucket, tie-break lowest price), `vah`/`val` (70% Value Area, `VALUE_AREA_PCT`).

`_find_nearest_nodes(profile, price)` (`volume_profile.py:99-148`, the P1a HVN/LVN precedent)
already does `sorted_levels = sorted(profile.items())` + strict local-extrema scan gated by
`HVN_MIN_VPOC_FRACTION=0.30` / `LVN_MAX_VPOC_FRACTION=0.20` (fraction of VPOC volume,
price/scale-invariant). This is EXACTLY the building block for shape classification. P1a
established the pattern: reuse the same profile/`sorted_levels`, add a pure function, wire into
`get_indicators()`'s existing per-TF loop.

## Feasibility: YES — histogram + VPOC position is enough for a first-cut heuristic

New pure helper `_classify_shape(profile, vpoc_price) -> (shape, bias)`, mirroring
`_find_nearest_nodes`'s signature/style, called from the SAME trade-TF loop at
`get_indicators()` (verified: `for tf in ("4h", "1D", "1W")` at line 921 — the trade-based
profile group, NOT the kline TFs `1M/6M/1Y` at line 958).

Proposed algorithm:
1. `sorted_levels = sorted(profile.items())`; `vpoc_idx = prices.index(vpoc_price)`;
   `vpoc_rel_pos = vpoc_idx / (n - 1)` (0 = bottom of range, 1 = top). New module constants
   `PROFILE_SHAPE_UPPER_THRESHOLD = 0.65`, `PROFILE_SHAPE_LOWER_THRESHOLD = 0.35`
   (same style as `HVN_MIN_VPOC_FRACTION`).
   - `vpoc_rel_pos >= UPPER` → `P_SHAPE` (volume concentrated toward the TOP of the range =
     absorption/support built underneath = LONG bias).
   - `vpoc_rel_pos <= LOWER` → `B_SHAPE` (volume concentrated toward the BOTTOM = SHORT bias).
   - else → `D_SHAPE` candidate (balanced/rounded distribution = NEUTRAL).
2. Bimodality override → `DOUBLE_DISTRIBUTION`: reuse the HVN candidate list from
   `_find_nearest_nodes`'s inner loop (`vol_i >= HVN_MIN_VPOC_FRACTION * vpoc_vol` local maxima).
   If `>= 2` qualifying HVN peaks separated by at least `N` bins
   (`PROFILE_SHAPE_MIN_PEAK_SEPARATION = 3`, ~$30) with a genuine LVN valley between them
   (`<= LVN_MAX_VPOC_FRACTION`), classify `DOUBLE_DISTRIBUTION` regardless of the P/B/D verdict.
3. `profile_bias_{tf}`: `P_SHAPE`→`LONG`, `B_SHAPE`→`SHORT`, `D_SHAPE`→`NEUTRAL`,
   `DOUBLE_DISTRIBUTION`→`NEUTRAL` (LOCKED by orchestrator: no directional bias for two clusters).

Thresholds (0.65/0.35, min-peak-separation 3) are HEURISTIC/unvalidated — flagged as tunable
constants, SCREENING-tier posture (same as P1a's HVN/LVN fraction gates and the depth detectors).
No empirical grounding claimed.

## Both-engine parity — FAVORABLE (same as P1a, UNLIKE CVD)

`VolumeProfileActor` uses the generic dict-loop auto-publish
(`backend_nautilus/.../volume_profile_actor.py:183-185`), NOT an explicit snapshot class like
CVD. Adding `profile_shape_{tf}` / `profile_bias_{tf}` to `get_indicators()`'s returned dict is
**zero actor-side wiring**. Legacy + Nautilus mirrors stay byte-identical; a cross-engine parity
test lands in the same PR.

## Warmup / None discipline

`None` (never a bogus shape/bias) until the trade-TF profile is non-empty — reuses the SAME
`if vp:` gate as vpoc/vah/val (`get_indicators():924`). `_classify_shape` also returns
`(None, None)` when the profile has `< 3` populated bins or the VPOC volume is `<= 0`
(same defensive posture as `_find_nearest_nodes`). No new guard state.

## Sim-time only

No new timers/wall-clock. `_classify_shape` reads the SAME per-trade `_profile` state that
VPOC/VAH/VAL already read (sim-time driven). No `MissingSimTimeError` surface expands.

## Catalog + reference YAML

`backend/llm/semantic_catalog.yaml` has an existing `volume_profile` family (per-TF
`vpoc/vah/val/position/tap/hvn/lvn` from P0/P1a). New `profile_shape_{tf}` / `profile_bias_{tf}`
keys extend the SAME family with matching `name`/`horizon`/`family`/`role_hint`/`requires_context`.
Reference/disabled-YAML precedent: `p1b_vwap_session_reclaim_reference.yaml` (`enabled: false`,
explicit "not tuned, not backtested for edge" description) — same shape for a
`p2c_profile_shape_p_reference.yaml`.

## Cribado cache rebuild implication

Touching `backend_nautilus/indicators/general/volume_profile.py` changes `code_hash`
(`docs/NAUTILUS_BACKTESTER_USAGE.md:619-623`). Any Cribado cache built before this change must
be rebuilt via `scripts/build_cache_nautilus.py` before trusting screening runs referencing the
new keys — documented follow-up, not a blocker (same posture as P1b).

## Scope estimate

~240-330 changed lines (calculator x2 engines + zero actor wiring + parity/fidelity/unit tests +
catalog + reference YAML). Comfortably under the 400-line review budget. Fully independent of
p2a/p2b (different module, favorable actor pattern).

## Open design questions for propose

- `profile_bias` FAMILY choice: it is DIRECTIONAL (LONG/SHORT/NEUTRAL). A directional family could
  feed archetypes coherently, OR a neutral/structure family avoids the p2a family lesson (over-eager
  directional archetype wiring). Design decision — flagged.
- `DOUBLE_DISTRIBUTION` bias: LOCKED to NEUTRAL by orchestrator (resolved).

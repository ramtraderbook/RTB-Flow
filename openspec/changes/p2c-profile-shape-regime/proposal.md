# Proposal: p2c — Profile Shape Regime

## Intent

The Volume Profile module publishes VPOC/VAH/VAL and (from p1a) nearest HVN/LVN, but nothing that
reads the SHAPE of the distribution. Traders classify profiles by shape (P/b/D/double) to infer
accumulation vs distribution vs balance. This change adds a screening-tier shape classifier so
strategy YAMLs and archetypes can condition on profile structure. Final piece (3 of 3) of the P2
split; p2a hidden-divergence and p2b confluence already shipped.

## Scope

### In Scope
- `profile_shape_{tf}`: `P_SHAPE` | `B_SHAPE` | `D_SHAPE` | `DOUBLE_DISTRIBUTION` for trade TFs `4h/1D/1W`.
- `profile_bias_{tf}`: `LONG` (P_SHAPE) | `SHORT` (B_SHAPE) | `NEUTRAL` (D_SHAPE AND DOUBLE_DISTRIBUTION — LOCKED).
- New pure helper `_classify_shape(profile, vpoc_price)` in `volume_profile.py`, byte-identical in both engines.
- Documented module constants (thresholds), not magic numbers.
- Cross-engine parity test + warmup/None + unit tests, all in this PR.
- Catalog entries in `semantic_catalog.yaml` (extend `volume_profile` family) + one disabled reference YAML.

### Out of Scope
- Anything CVD (p2a/p2b done). FlowContextScore (P3). Kline TFs `1M/6M/1Y`. Empirical threshold tuning.

## Capabilities

### New Capabilities
- None (extends existing volume-profile behavior; no new capability domain).

### Modified Capabilities
- `volume-profile`: adds `profile_shape_{tf}` / `profile_bias_{tf}` requirements for trade TFs, with
  shape taxonomy, bias mapping (double→NEUTRAL locked), and None-on-warmup guarantees.

## Approach

New pure helper mirrors `_find_nearest_nodes` style. From `sorted(profile.items())`, compute
`vpoc_position = (vpoc_price - min_price) / (max_price - min_price)`: `>= UPPER(0.65)`→P_SHAPE/LONG,
`<= LOWER(0.35)`→B_SHAPE/SHORT, else D_SHAPE/NEUTRAL. Bimodality override: `>= 2` HVN peaks (reuse the p1a HVN candidate scan)
separated by `>= 3` bins with an LVN valley between → DOUBLE_DISTRIBUTION/NEUTRAL. Wired into the
existing trade-TF loop (`get_indicators()`, `for tf in ("4h","1D","1W")`); the Nautilus actor
auto-publishes via its generic dict-loop (zero actor wiring). Thresholds are documented,
heuristic, tunable, SCREENING-tier — no empirical claim.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend/indicators/general/volume_profile.py` | Modified | `_classify_shape` + 2 keys/TF in `get_indicators()` |
| `backend_nautilus/indicators/general/volume_profile.py` | Modified | Byte-identical mirror |
| `backend/llm/semantic_catalog.yaml` | Modified | Extend `volume_profile` family; new keys |
| `backend/signals/strategies/*_reference.yaml` | New | One disabled reference YAML |
| tests (both engines) | New | Parity + warmup/None + unit classification |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Directional `profile_bias` family over-wires archetypes (p2a lesson) | Med | Design decision flagged; favor neutral/structure family unless user confirms directional |
| Thresholds mislabel shapes | Med | Documented tunable constants; SCREENING-tier; None on thin profiles |
| Engine drift | Low | Mandatory cross-engine parity test in same PR |
| Stale Cribado cache | Low | Documented rebuild via `build_cache_nautilus.py` post-merge |

## Rollback Plan

Revert the PR commit. New keys are additive (no consumer until reference YAML enabled), so removal
is clean; rebuild Cribado cache to drop the code_hash bump.

## Dependencies

None. Fully independent of p2a/p2b. No new libraries.

## Success Criteria

- [ ] `profile_shape_{tf}` / `profile_bias_{tf}` published for `4h/1D/1W`; `None` on warmup (never a default shape).
- [ ] Both engines byte-identical; cross-engine parity test green.
- [ ] Sim-time only; determinism tests pass; catalog entries validate.
- [ ] Diff < 400 changed lines.

## Proposal question round

Executor cannot ask directly. Assumptions needing user review:
1. `profile_bias` FAMILY: directional-family (feeds archetypes coherently) vs neutral/structure
   family (safer re: p2a over-wiring lesson)? Default assumption: neutral/structure family.
2. Threshold defaults (UPPER 0.65 / LOWER 0.35 / peak-separation 3 bins) accepted as starting
   heuristics pending backtest? Default: yes, documented as tunable.

# Proposal: CVD Divergence Multi-TF Confluence

## Intent

Per-TF CVD divergence keys (regular + hidden, 5 TFs) now exist, but strategies must
hand-wire multiple `cvd_divergence_{tf}` conditions to express "divergence agrees
across timeframes" — a common, higher-conviction order-flow signal. Add two
pre-aggregated confluence booleans so a single YAML condition captures multi-TF
agreement. Aggregation-only change; reads already-published values.

## Scope

### In Scope
- `cvd_divergence_bullish_confluence` (bool): True iff BULLISH divergence
  (`cvd_divergence_{tf}=="BULLISH"` OR `cvd_divergence_hidden_{tf}=="BULLISH"`) on
  ≥ 2 of [15m, 1h, 4h].
- `cvd_divergence_bearish_confluence` (bool): mirror for BEARISH.
- Both engines (Legacy + Nautilus), identical keys; cross-engine parity test.
- Catalog entries + one disabled reference YAML.

### Out of Scope
- Profile-shape regime (p2c).
- Any change to per-TF divergence detection (p2a, shipped).
- New TFs, tunable thresholds, or a dedicated aggregation actor.

## Capabilities

### New Capabilities
- None.

### Modified Capabilities
- `cvd-divergence`: add two non-TF-suffixed scalar confluence booleans derived from
  the existing per-TF regular+hidden divergence keys (delta spec).

## Approach

Compute in the existing CVD owner, no new actor. Legacy: inside
`OrderFlowModule._update_period_indicators` after per-TF keys publish. Nautilus:
inside `CVDActor.on_bar` right after `set_snapshot(tf, snapshot)`, reading
`registry.get(f"cvd_divergence_{t}")` / `..._hidden_{t}` for [15m,1h,4h] and calling
`registry.set(<bool_key>, val)`. Per-TF OR, then count ≥ 2 (LOCKED rule). Because the
keys are plain scalars, no `CVDSnapshot`/`set_snapshot` signature change (simpler than
p2a). Sim-time only; pure function of published state; deterministic.

**Warmup semantics (key design decision — see Risks):** recommend monotonic tri-state
— ≥ 2 non-None reads match direction → True; else if any source read is None → None;
else False. False only when all 3 TFs warmed and < 2 agree, mirroring P1b `_reclaim`
(never false-fire before inputs exist).

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend/indicators/orderflow/cvd.py` + `backend_nautilus/.../cvd.py` | Modified | confluence helper + 2 keys |
| `backend_nautilus/indicators/orderflow/cvd_actor.py` | Modified | 2 `registry.set` after `set_snapshot` |
| `backend/indicators/orderflow/module.py` | Modified | publish in period-indicator update |
| `backend/llm/semantic_catalog.yaml` + reference YAML | New/Modified | catalog + disabled YAML |
| tests | New | parity + warmup/None + count-threshold |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| False-vs-None on warmup wrong choice | Med | Recommend tri-state None-during-warmup; finalize in spec/design |
| Cross-engine key drift | Low | Parity test both engines |
| Stale Cribado cache post-merge | Med | Rebuild via `build_cache_nautilus.py` |

## Rollback Plan

Revert the branch; keys are additive and consumed only by opt-in (disabled) YAML.
No migration, no state.

## Dependencies

- p2a (`cvd_divergence_hidden_{tf}`) merged — verified present in worktree.

## Success Criteria

- [ ] Both booleans published by both engines with identical values (parity test).
- [ ] Count ≥ 2 of [15m,1h,4h] with per-TF regular-OR-hidden matching direction.
- [ ] Warmup returns None (not false False) until inputs are determinate.
- [ ] Catalog + reference YAML added; Cribado rebuild documented.

## Proposal question round (for orchestrator/user)

Confluence rule is LOCKED, but one product decision remains: on warmup, should
confluence be `False` (task's literal default) or `None` (exploration recommendation,
P1b precedent)? Recommended: `None` while any source TF is unwarmed, `False` only when
all 3 are warmed and < 2 agree. Confirm or override before spec/design.

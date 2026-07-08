# Proposal — p2a-cvd-hidden-divergence (CVD HIDDEN divergence)

**Change name:** `p2a-cvd-hidden-divergence`
**Phase:** P2, change 1 of 3 (p2b-confluence and p2c-profile-shape are SEPARATE later changes)
**Artifact store:** openspec
**Worktree (write):** `C:/Users/ramir/p2wt` · branch `feat/p2a-cvd-hidden-divergence` (based on origin/master, P0 + P1 merged)

---

## Intent

Strategies can read REGULAR CVD divergence (reversal signal: price LL / CVD HL, or price HH / CVD LH)
but have NO vocabulary for **hidden** divergence — the trend-CONTINUATION variant that fires on
pullbacks inside an existing trend (price Higher Low while CVD Lower Low → bullish continuation;
price Lower High while CVD Higher High → bearish continuation). Hidden divergence is a core order-flow
continuation primitive that today cannot be expressed in any YAML. This change adds it ALONGSIDE the
regular signal, without touching regular's outputs.

## Scope

### In Scope
- New flat registry keys, published for the SAME TFs the existing `cvd_divergence_{tf}` is published for:
  - `cvd_divergence_hidden_{tf}` — "BULLISH" (price HL + CVD LL) / "BEARISH" (price LH + CVD HH) / `None`.
  - `cvd_divergence_hidden_{tf}_strength` — "STRONG"/"WEAK"/`None`, mirroring regular semantics
    (STRONG if `bars_ago <= 2`).
  - `cvd_divergence_hidden_{tf}_bars_ago` — int, mirroring regular semantics (defaults `0` when no
    divergence, same as regular).
- Factor a shared `_find_pivots(prices) -> (min_indices, max_indices)` helper reused by BOTH the
  existing `check_divergence()` and a NEW sibling `check_divergence_hidden()`, so REGULAR's output is
  byte-for-byte unchanged.
- Mirror ALL changes across BOTH engines (`backend/` Legacy + `backend_nautilus/` canonical),
  publishing IDENTICAL flat keys, with a cross-engine parity test in the SAME PR.
- Extend `semantic_catalog.yaml` `cvd_divergence_{tf}` family with hidden entries + one reference
  disabled YAML (`enabled: false`).

### Out of Scope
- Confluence booleans (`cvd_divergence_*_confluence`) → **p2b** (hard dependency on these hidden keys).
- Profile-shape regime → **p2c**.
- Any change to the REGULAR `check_divergence()` return contract or its published keys (extend only).

## Capabilities

### New Capabilities
- `cvd-hidden-divergence`: CVD hidden (trend-continuation) divergence keys —
  `cvd_divergence_hidden_{tf}` + `_strength` + `_bars_ago` — sim-time deterministic, dual-engine
  identical, warmup-safe (`None`).

### Modified Capabilities
- None. Additive keys inside existing `get_all_indicators()`; the regular `cvd_divergence_{tf}` family
  contract is unchanged.

## Approach

- **Shared pivot helper (zero-regression):** extract `min_indices`/`max_indices` scan into
  `_find_pivots()`. `check_divergence()` calls it and keeps its exact logic/output; regression test
  asserts regular outputs are identical before/after the refactor.
- **`check_divergence_hidden()`:** same 10-bar warmup guard, same pivot lists, mirrored comparisons
  (BULLISH `prices[i2] > prices[i1] and cvds[i2] < cvds[i1]`; BEARISH `prices[i2] < prices[i1] and
  cvds[i2] > cvds[i1]`). Returns the same-shaped dict; `bars_ago`/`strength` computed exactly as
  regular.
- **CVD wiring tax (NOT free, unlike VWAP/VP):** CVD publishes via an explicit `CVDSnapshot` class,
  not the generic dict-loop. Adding 3 keys touches THREE Nautilus files —
  `cvd.py` (`get_all_indicators()`), `cvd_actor.py` (`CVDSnapshot` +3 params, `on_bar` +3 kwargs),
  `registry/adapter.py` (`set_snapshot()` +3 lines) — PLUS the Legacy `cvd.py` + `module.py` publish
  site. Budget for this.
- **No new timers / wall-clock:** reads the same bar-close-driven history regular divergence reads
  (sim-time via `_last_ts_s`). No `MissingSimTimeError` surface expands.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/indicators/orderflow/cvd.py` | Modified | `_find_pivots` + `check_divergence_hidden` + 3 keys |
| `backend_nautilus/indicators/orderflow/cvd_actor.py` | Modified | `CVDSnapshot` +3 params; `on_bar` +3 kwargs |
| `backend_nautilus/registry/adapter.py` | Modified | `set_snapshot()` +3 explicit key lines |
| `backend/indicators/orderflow/cvd.py` | Modified | mirror helper + hidden method + keys |
| `backend/indicators/orderflow/module.py` | Modified | publish 3 hidden keys (Legacy) |
| `backend/llm/semantic_catalog.yaml` | Modified | extend `cvd_divergence_{tf}` family (TF subset if needed) |
| `backend/signals/strategies/*.yaml` | New | one reference disabled strategy |
| tests (both engines) | New | parity + regular-unchanged regression + warmup-None |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Refactor to `_find_pivots` alters REGULAR divergence output | Med | Regression test asserting regular keys byte-identical before/after; extend-only |
| CVD snapshot-class wiring missed in one of 3 files → hidden key absent in Nautilus | Med | Cross-engine parity test asserts all 3 hidden keys present + equal both engines |
| Two-engine drift (Legacy vs Nautilus) | Med | Cross-engine parity test in same PR |
| Warmup emits bogus direction / `0.0` instead of `None` | Med | Reuse 10-bar guard via shared helper; dedicated warmup-`None` test |
| Exceeds 400-line review budget (~350-420 est.) | Med | Scope catalog to highest-value TFs (not all 5); if still over, declare `size:exception` or slice catalog into a tail commit |
| Stale Cribado cache after `code_hash` drift | High | Rebuild `scripts/build_cache_nautilus.py` post-merge before trusting screening on new keys |

## Rollback Plan

Additive-only. Revert the feature branch (or the calculator + actor + catalog commits); no persisted
schema migration. REGULAR divergence keys are untouched, so reverting cannot regress current behavior.
Rebuild Cribado cache after revert to clear `code_hash` drift.

## Dependencies

- P0 + P1 merged into base branch (present). No new libraries (no scipy).
- Sequences BEFORE p2b (confluence booleans depend on the hidden keys this change publishes).

## Success Criteria

- [ ] `cvd_divergence_hidden_{tf}` + `_strength` + `_bars_ago` published for the same TFs as regular
      `cvd_divergence_{tf}`, both engines, identical flat keys.
- [ ] Hidden BULLISH = price HL + CVD LL; hidden BEARISH = price LH + CVD HH (mirrored conditions).
- [ ] REGULAR `check_divergence()` outputs byte-for-byte unchanged (regression test green).
- [ ] Hidden keys return `None` (never `0.0` / never a bogus direction) on warmup / insufficient pivots.
- [ ] `_strength`/`_bars_ago` mirror regular metadata semantics exactly.
- [ ] Cross-engine parity test green; determinism preserved (sim-time only).
- [ ] Catalog entries surface in Generator; reference disabled YAML validates.
- [ ] Cribado cache-rebuild step documented in verify plan.

## Proposal question round

Interactive product questions could not be asked directly (delegated executor, no user channel). The
task framing is prescriptive, so the residual product decisions are narrow. Proceeding on the
assumptions below; orchestrator/user should confirm or correct before spec locks:

1. **TF coverage of the published keys** — the task says "for the same TFs the regular
   `cvd_divergence` is published for." *Assumption:* mirror regular's exact TF set for the KEYS;
   catalog coverage may be trimmed to a TF subset (e.g. 15m/1h/4h) if the full set pushes the diff
   over the 400-line budget, noting a `size:exception` otherwise.
2. **`bars_ago` on no-divergence** — regular returns `0` (not `None`) when there is no divergence.
   *Assumption:* hidden mirrors this EXACTLY (`bars_ago=0`, `strength=None`, `divergence=None`) so
   metadata semantics are identical to regular. The "never 0.0 / never bogus direction" rule applies
   to the divergence DIRECTION and strength, not to the `bars_ago` sentinel.
3. **Simultaneous regular + hidden** — mathematically both cannot be the active verdict on the same
   pivot pair, but both keys are independent per bar. *Assumption:* they are published independently;
   a YAML reading both is intentional, not a bug.

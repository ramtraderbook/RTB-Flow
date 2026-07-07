# Proposal — p1b-vwap-events (VWAP EVENT/STATE signals)

**Change name:** `p1b-vwap-events`
**Phase:** P1, change 2 of 2 (the VWAP-events half; p1a VP enrichment already shipped)
**Artifact store:** openspec
**Worktree (write):** `C:/Users/ramir/p1bwt` · branch `feat/p1b-vwap-events` (based on origin/master, P0 + P1a merged)

---

## Intent

Strategies can read VWAP *position* ("ABOVE"/"BELOW") and *taps*, but have no vocabulary for
VWAP **dynamics**: whether price just *reclaimed* VWAP, how *stretched* it is from the mean, and
whether the VWAP itself is *trending*. These are core order-flow entry/context primitives.
p1a shipped the low-risk VP enrichment; p1b adds the higher-risk VWAP-event half, which
introduces genuinely NEW stateful mechanics (a crossing state machine + a value-history buffer)
— not just pure functions over already-computed values.

## Scope

### In Scope
- New registry keys for **session** (`vwap.py` / `VWAPMultiPeriod`) and **weekly**
  (`vwap_multiperiod.py` / `MultiPeriodVWAPCalculator`); extend to **monthly** (and
  semiannual/annual) ONLY if trivial (SD/position already computed there):
  - `vwap_{period}_reclaim` — fires on BELOW→ABOVE (long) or ABOVE→BELOW (short) crossing.
    NEW state machine (precedent `_BreakoutTracker`) + sim-time cooldown (reuse `_VwapTapTracker`
    bookkeeping). MUST NOT false-fire on first observation (no prior side).
  - `vwap_{period}_stretch` (str) — "NORMAL" / "STRETCHED_ABOVE_1SD" / "STRETCHED_ABOVE_2SD" /
    "STRETCHED_BELOW_1SD" / "STRETCHED_BELOW_2SD". Pure categorization of existing 1sd/2sd bands.
  - `vwap_{period}_slope` (str) — "RISING" / "FALLING" / "FLAT" vs VWAP N bars ago (N=3 default),
    via a NEW bounded sim-time-keyed `deque(maxlen=N+1)` value-history buffer + flat-band deadzone.
- Mirror ALL changes across BOTH engines (`backend/` + `backend_nautilus/`), byte-identical, with a
  cross-engine parity test in the SAME PR.
- Extend `semantic_catalog.yaml` `vwap_position` family + one reference disabled YAML strategy
  (`enabled: false`) consuming a new state key.
- Fidelity/parity/warmup tests.

### Out of Scope
- VP enrichment (shipped p1a); hidden divergence / profile shape (P2); confluence score (P3).
- Fixing the pre-existing `0.0`-on-warmup SD-band bug (optional only if trivial in a touched path).

## Capabilities

### New Capabilities
- `vwap-event-signals`: VWAP reclaim (crossing state machine), stretch (SD-band categorization),
  and slope (value-history trend) registry keys, sim-time deterministic, dual-engine identical.

### Modified Capabilities
- None (additive keys inside existing `get_indicators()` dicts; no requirement change to existing VWAP keys).

## Approach

- **`_stretch`** (low risk): pure fn of `(price, vwap, sd)` already in scope in `get_indicators()`;
  returns `None` until `sd > 0`. Same shape as p1a/P0 inline categorization.
- **`_reclaim`** (higher risk): new `_ReclaimTracker`-style object modeled on `_BreakoutTracker`,
  storing previous ABOVE/BELOW per period, detecting the transition, gating re-fire with a
  sim-time cooldown. Returns `None` until ≥2 position observations exist.
- **`_slope`** (higher risk): new bounded `deque[(now_s, vwap)]` of length `N+1`, sampled once per
  publish-throttle cycle inside the calculator; sign-of-delta with a flat deadzone; sim-time only
  (fail-loud `MissingSimTimeError`, never `datetime.now()`). Returns `None` until buffer full.
- Any new key added to `get_indicators()` is auto-published by the actor's generic loop — no actor wiring.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend/indicators/general/vwap.py` | Modified | session reclaim/stretch/slope |
| `backend_nautilus/indicators/general/vwap.py` | Modified | mirror (fail-loud sim-time) |
| `backend/indicators/general/vwap_multiperiod.py` | Modified | weekly (+monthly?) reclaim/stretch/slope |
| `backend_nautilus/indicators/general/vwap_multiperiod.py` | Modified | mirror |
| `backend/llm/semantic_catalog.yaml` | Modified | extend `vwap_position` family |
| `backend/signals/strategies/*.yaml` | New | one reference disabled strategy |
| tests (both engines) | New | fidelity + cross-engine parity + warmup-None |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| New bounded state (buffer + state machine) leaks wall-clock or false-fires | Med | sim-time-only append; fail-loud `MissingSimTimeError`; explicit first-observation/warmup=`None` tests |
| `vwap.py` vs `vwap_multiperiod.py` naming swap → edit wrong file for "session"/"weekly" | Med | Spec/design MUST use exact file:class pairs |
| Warmup returns `0.0`/`False` (copying pre-existing band bug) | Med | New keys MUST return `None`; dedicated warmup tests |
| Two-engine drift | Med | Cross-engine parity test in same PR |
| Exceeds 400-line review budget (as p1a did) | Med | Track slope/reclaim/tests; if over, chain PRs (state-machine slice vs categorization slice) |
| Stale Cribado cache after `code_hash` drift | High | Rebuild `build_cache_nautilus.py` post-merge before trusting screening on new keys |

## Rollback Plan

Additive-only. Revert the feature branch (or the calculator+catalog commits); no persisted-schema
migration. Existing VWAP keys are untouched, so reverting cannot regress current behavior. Rebuild
Cribado cache after revert to clear `code_hash` drift.

## Dependencies

- P0 + P1a merged into base branch (present). No new libraries (no scipy).

## Success Criteria

- [ ] `vwap_{period}_reclaim/_stretch/_slope` published for session + weekly (+monthly if trivial), both engines.
- [ ] All three return `None` (never `0.0`/`False`) on warmup / no-prior-side / buffer-not-full.
- [ ] Reclaim never false-fires on first observation; re-fires only after cooldown.
- [ ] Slope buffer is sim-time-keyed, bounded, no wall-clock leak (fidelity test green).
- [ ] Cross-engine parity test green; determinism preserved.
- [ ] Catalog entries surface in Generator; reference disabled YAML validates.
- [ ] Cribado cache-rebuild step documented in verify plan.

## Proposal question round

Interactive product questions on reclaim semantics could not be asked directly (delegated
executor, no user channel). Proceeding on the assumptions below; the orchestrator/user should
confirm or correct before spec locks:

1. **Reclaim shape** — bool `vwap_{period}_reclaim` OR directional categorical
   ("LONG_RECLAIM"/"SHORT_RECLAIM"/`None`)? *Assumption:* directional categorical (richer for
   YAML long/short gating; matches existing "ABOVE"/"BELOW" string convention).
2. **Cooldown per period** — one duration or per-period? *Assumption:* reuse existing
   `_VwapTapTracker` defaults (session 180s; weekly 300s), tunable in design.
3. **Slope N** — bars-ago window. *Assumption:* N=3, sampled per publish-throttle cycle, with a
   bps-based flat deadzone (exact threshold = design decision).
4. **Reclaim + stretch same tick** — can both fire simultaneously (reclaim VWAP then stretch past
   1SD)? *Assumption:* allowed and independent (they answer different questions); document that a
   YAML ANDing both is intentional, not a bug.

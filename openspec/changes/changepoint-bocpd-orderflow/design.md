# Design: Bayesian Online Changepoint Detection (BOCPD) OrderFlow Actor

## Technical Approach

Additive, CANONICAL-only (`backend_nautilus/`). Mirror the existing pure-calculator +
thin-actor split (`DeltaCalculator` / `DeltaActor`, `delta.py` + `delta_actor.py`): a
dependency-free `ChangepointDetector` implements the BOCPD run-length recursion (unit-testable,
determinism-testable in isolation), and a `ChangepointActor` (subclass of `BaseAccumulatorActor`,
like `DeltaActor:64`) is the only Nautilus seam. Standalone — zero coupling to
`MarketModeClassifier` (spec Requirement "SCREENING-Tier … Zero Coupling"). Implements
spec `specs/changepoint-detection/spec.md` verbatim.

## The Math (Adams & MacKay 2007, conjugate NIG → Student-t predictive)

**State per TF**: parallel arrays indexed by run length `r ∈ [0, R_max]`:
- `logp[r]` = log run-length message (unnormalized `P(r_t=r | x_1:t)` in log-space)
- sufficient-statistic vectors `(μ_r, κ_r, α_r, β_r)` of the Normal-Inverse-Gamma posterior
  for the hypothesis "current run has length r".

**Prior (fresh run, r=0 reset)**: `(μ0, κ0, α0, β0)`.

**Predictive** (marginal over unknown mean & variance) is Student-t. For observation `x` under
hypothesis `r`, `ν_r = 2α_r`, scale `σ²_r = β_r(κ_r+1)/(α_r κ_r)`:

```
log π(x|r) = lgamma((ν_r+1)/2) − lgamma(ν_r/2) − 0.5·log(ν_r·π·σ²_r)
             − ((ν_r+1)/2)·log(1 + (x−μ_r)² / (ν_r·σ²_r))
```

**Sufficient-statistic update** (hypothesis `r` → grows to `r+1` on observing `x`):

```
κ' = κ_r + 1
μ' = (κ_r·μ_r + x) / (κ_r + 1)
α' = α_r + 0.5
β' = β_r + κ_r·(x − μ_r)² / (2·(κ_r + 1))
```

**Recursion (log-space, per new bar observation `x_t`)**:

```
g[r]   = logp[r] + log π(x_t|r)              # joint predictive mass, all r
grow[r+1] = g[r] + log(1 − H)                # growth: run continues
cp0       = logsumexp_r( g[r] ) + log(H)     # changepoint: run resets to 0
logp_new  = [cp0, grow[0], grow[1], …]       # prepend r=0
logp_new -= logsumexp(logp_new)              # normalize → Σ exp = 1
```

**`changepoint_prob` is `P(r_t <= k)`, NOT `P(r_t=0)` alone** (WHY, see below):
`changepoint_prob = exp(logsumexp(logp_new[0 : k+1]))` where `k = CHANGEPOINT_SHORT_RUN_WINDOW`
(default `3`, clamped to `len(logp_new)-1`).
`run_length (MAP) = argmax_r logp_new[r]`.

### WHY `P(r_t=0)` alone is a degenerate, non-data-driven signal

Under a **constant** hazard rate `H`, `P(r_t=0 | x_1:t)` is an algebraic identity, not a
data-driven signal. Expand one recursion step: the changepoint branch contributes mass
`logsumexp_r(g[r]) + log(H)` to the new `r=0` hypothesis; the growth branch contributes the
**same total mass** `logsumexp_r(g[r])` (scaled by `(1-H)`) spread across `r>=1`. After
normalization, both branches divide by the identical total `logsumexp(g)`, so:

```
P(r_t=0) = H · Σ_r g[r]  /  Σ_r g[r]  =  H
```

for **every** observation, calm or broken — independent of the predictive likelihoods
`π(x_t|r)`. This was verified both algebraically and empirically during implementation: the
original design (`changepoint_prob = exp(logp_new[0])`) pinned `changepoint_prob_{tf} ≈
CHANGEPOINT_HAZARD_RATE` (`≈0.004`) forever, so `changepoint_detected_{tf}` (threshold `0.5`)
could never fire — the feature's headline signal was dead on arrival.

**Fix (standard BOCPD practice)**: publish the posterior mass on **short run-lengths**,
`P(r_t <= k)`, instead of the single point `P(r_t=0)`. This sum is genuinely data-driven because
each term `P(r_t=r)` for `r >= 1` depends on the growth-branch predictive likelihoods computed
under the OLD regime's sufficient statistics — those likelihoods collapse when a real break
occurs (the old regime's Student-t predictive assigns very low probability to the new,
shifted/rescaled observations), which pushes posterior mass toward `r=0` on the *following*
bars (the changepoint branch keeps injecting fresh mass at `r=0` every step while old-regime
growth hypotheses lose likelihood). Concretely:

- During a long calm run, mass concentrates at large `r` (the persistent regime keeps winning
  the growth-vs-changepoint comparison) → `P(r_t<=k) ≈ H + tiny ≈` near `0` (LOW, honestly
  reflects "no break").
- Right after a real regime break, the old-regime growth hypotheses' predictive likelihood
  collapses relative to the fresh `r=0` hypothesis → mass shifts onto small run-lengths within a
  few bars → `P(r_t<=k)` rises sharply toward `1` (HIGH), crossing the detection threshold.

**Why `k=3`**: small enough to react within ~1-2 bars of a hard break (spec "Hard break
recovers a sharp posterior" — a hard break should visibly move the published probability, not
lag many bars behind); wide enough to avoid re-degenerating toward the single `r=0` bin (`k=0`
would just be the original broken `P(r_t=0)` behavior). `k=3` was chosen as the smallest window
past the degenerate case that empirically produces a clear separation between calm-run and
post-break probability during apply-time verification; it remains a documented, overridable
constructor parameter (`CHANGEPOINT_SHORT_RUN_WINDOW`), consistent with the existing
"spec-tunable defaults" pattern for `CHANGEPOINT_HAZARD_RATE` / `CHANGEPOINT_WARMUP_BARS`.

**Log-space is REQUIRED** (spec "Numerical Stability"): a calm 10k-bar run multiplies
`(1−H)≈0.996` per step; linear messages underflow to 0.0 in ~5k steps. Log messages +
`logsumexp` normalization never underflow. Rationale over linear+renorm: `logsumexp` is one
stable primitive; linear renorm still loses precision in the predictive product.

**Truncation** (`R_max=500`): after the grow step the vector would reach length `t+1`. Cap it:
fold indices `> R_max` into a single boundary bin at index `R_max` (`logsumexp` of the folded
messages), and keep the sufficient stats of the LONGER-running (index `R_max`) hypothesis for
that bin — it is the better estimate of the persistent regime. Renormalize. Bin `R_max` means
"run length ≥ 500". Guarantees O(R_max) memory/step and no unbounded growth.

## Architecture Decisions

| Decision | Choice | Rejected | Rationale |
|---|---|---|---|
| Input cadence | **per-BAR** delta on `on_bar` | per-tick | 1 obs/bar bounds run-length vector to ~bars-elapsed, capped at R_max; per-tick → unbounded, high variance, unstable predictive, per-tick recursion cost at high vol |
| Observation source | read closed-bar `delta_{tf}` from registry (produced by `DeltaActor`) | recompute delta internally | Spec locks "same observation produced by DeltaActor"; planner orders `ChangepointActor` after `DeltaActor` so its `on_bar` sets `delta_{tf}` first (Nautilus delivers bars to actors in registration order) |
| Predictive model | Gaussian unknown mean+var → **Student-t** (NIG conjugate) | Normal known-variance | Order-flow delta variance is unknown and regime-dependent; heavy-tailed Student-t is robust to the outlier bar that signals the break itself |
| Numerical repr | **log-space + logsumexp** | linear + periodic renorm | Underflow-proof across 10k calm bars (spec scenario) |
| Class split | pure `ChangepointDetector` + thin `ChangepointActor` | monolithic actor | Determinism/stability tests run on the pure class with zero Nautilus deps (mirror `DeltaCalculator`) |
| Detection method | `alpha=CUSUM`? No — Bayesian posterior `P(r_t<=k)`, short-run-length window | CUSUM / fixed threshold / `P(r_t=0)` alone | CUSUM needs a hand-tuned threshold per regime (the brittleness we replace); BOCPD self-calibrates the predictive online; `P(r_t=0)` alone is a degenerate constant-hazard identity (`==H` always) — rejected after algebraic + empirical verification, see "WHY `P(r_t=0)` alone is degenerate" above |
| MarketMode | fully standalone actor | feed/couple classifier | Owner-locked; independent second horizon |

## Data Flow

```
TradeTick ─► DeltaActor.on_trade_tick ─► delta accum
Bar(close 5m) ─► DeltaActor.on_bar ─► registry.set("delta_5m", x_t)   [ordered first]
              └► ChangepointActor.on_bar ─► x_t = registry.get("delta_5m")
                     └► ChangepointDetector.update(tf, x_t)  # posterior EVERY bar
                        └► registry.set(changepoint_prob_5m / _detected_5m / _run_length_5m)
```

Sim-time only: `bar.ts_event // 1_000_000` (like `vwap_actor.py:151`). Publish throttle uses the
sim-ms idiom of `vwap_actor.py:164`, but **only gates `registry.set`** — `detector.update` runs
on every bar (spec "Publish Throttling Never Alters the Posterior Math"). Per-bar cadence makes
the throttle effectively a no-op safeguard for accelerated replay.

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/indicators/orderflow/changepoint.py` | Create | Pure `ChangepointDetector`: NIG state, log-space recursion, truncation, warmup |
| `backend_nautilus/indicators/orderflow/changepoint_actor.py` | Create | `ChangepointActor(BaseAccumulatorActor)`: `on_bar` reads `delta_{tf}`, updates, publishes |
| `backend_nautilus/backtest/actor_planner.py` | Modify | `_actors_for_ref` (~`:440`) add branch; `FULL_ACTOR_ORDER` (~`:50`) insert after `DeltaActor` |
| `backend/llm/semantic_catalog.yaml` | Modify | Append `changepoint_*` block under `orderflow:` (manual block, precedent: trade_velocity `:6455`) |
| `docs/BACKTEST_INDICATOR_TIERS.md` | Modify | SCREENING-tier `changepoint_*` rows |
| `manual/INDICATOR_MODULES_3X.md` | Modify | BOCPD definition |
| `backend_nautilus/tests/test_changepoint_*.py` | Create | Pure-class + actor + planner + determinism + stability |

## Interfaces / Contracts

**Config constants** (module-level in `changepoint.py`, all fixed → bit-exact determinism):

```python
CHANGEPOINT_INPUT_SERIES  = "delta"     # swappable; recursion never branches on it
CHANGEPOINT_HAZARD_RATE   = 1 / 250     # H; expected run ≈ 250 bars
CHANGEPOINT_PRIOR         = (0.0, 1.0, 1.0, 1.0)   # (μ0, κ0, α0, β0) — weak; data dominates in a few bars
CHANGEPOINT_MAX_RUN_LENGTH = 500        # R_max
CHANGEPOINT_DETECT_THRESHOLD = 0.5
CHANGEPOINT_WARMUP_BARS   = 20
CHANGEPOINT_SHORT_RUN_WINDOW = 3         # k; changepoint_prob = P(r_t <= k)
CHANGEPOINT_PUBLISH_THROTTLE_MS = 500   # gates publish only
TIMEFRAMES = ("5m","15m","1h","4h","1D")   # per-TF independent posterior
```

```python
class ChangepointDetector:
    def update(self, tf: str, x: float, now_ts_ms: int) -> None: ...  # runs recursion
    def get_all_indicators(self, tf: str) -> dict[str, float|bool|int]: ...
    # keys: changepoint_prob_{tf}, changepoint_detected_{tf}, changepoint_run_length_{tf}
```

Warmup (spec "Fail-Closed Defaults", Round-2 Judgment-Day fix — supersedes the original
"Safe Defaults" `0.0`/`False` contract): before `WARMUP_BARS` obs → `prob=None`, `detected=None`,
`run_length=count`. The original `0.0`/`False` choice was fail-OPEN: `TriggerEvaluator`
short-circuits any `None` registry value to "condition not met" for every operator, so a
`changepoint_prob_5m < 0.3` calm-regime filter fired vacuously TRUE on `0.0` during warmup. `None`
makes the same filter correctly NOT-MET during warmup. `run_length` stays a real, non-vacuous
bars-since-start count (not `None`) — there is no probability/verdict fail-open risk there.
`now_ts_ms=None` at the seam raises `MissingSimTimeError` (`indicators/errors.py`) — no
wall-clock fallback.

**Planner edits** (`actor_planner.py`):

```python
# _actors_for_ref, after the ("delta_",) branch (:440):
if _has_any_prefix(key, ("changepoint_",)):
    return {"ChangepointActor", "DeltaActor"}   # DeltaActor produces the input
# FULL_ACTOR_ORDER: insert "ChangepointActor" immediately after "DeltaActor" (:50)
```

STRICT mode then admits referencing YAMLs as `VALIDATED` (spec "Planner Integration").

## Testing Strategy

| Layer | What | Approach |
|---|---|---|
| Unit (pure) | Injected break fires within N bars; calm → no false break | Synthetic series: 200 calm N(0,1) + step to N(8,1); assert `prob` spikes, `run_length`→0 |
| Unit (pure) | Determinism | Two runs over identical 5k series → bit-exact `prob/detected/run_length` |
| Unit (pure) | Numerical stability | 10k calm obs: no NaN/inf, `sum(exp(logp))==1±1e-9` each step, vector length ≤ R_max+1 |
| Unit (pure) | Warmup | obs 1 → `None/None/0` (fail-closed), no raise; `run_length` grows monotonically |
| Actor | Planner instantiates for referencing YAML; ordered after DeltaActor | `test_actor_planner.py` |
| Actor | Throttle never alters posterior | Same series throttled vs not → identical internal `logp` |
| Fidelity | No wall-clock | `test_no_wall_clock_backtest_paths.py` scans new files |

## Migration / Rollout

No data migration. Additive; `git revert` restores prior actor count. Only durable side effect:
intentional Nautilus cache-key hash change → documented Cribado cache rebuild. SCREENING-tier —
Cribado PnL/WR never promotes.

## Resolved Decisions (post-apply, Judgment-Day Round 1 hardening)

### D1 — `ChangepointActor` is registered SCREENING in `actor_trust_tiers`

`backend_nautilus/backtest/actor_planner.py`'s `ActorPlan.actor_trust_tiers` /
`is_promotable` promotion-honesty gate previously only listed the depth
actors (`DepthSnapshotActor`/`WallActor`/`StackingActor`/`ExhaustionActor`).
`ChangepointActor` was missing, so a changepoint-only strategy plan reported
`is_promotable=True` — a silent violation of the owner's locked "SCREENING-tier
only, never self-promote" rule for this feature (proposal.md, spec
"SCREENING-Tier Documentation and Zero Coupling").

**Fix**: `ChangepointActor` is now added to `actor_trust_tiers` (tier value
`"SCREENING"`, via a new generic `SCREENING_TRUST_TIER` alias of
`DEPTH_ACTOR_TRUST_TIER` so the constant name doesn't read as depth-specific).

**Rationale — distinct from the depth actors' reason**: the depth actors are
SCREENING because they publish bucketed-DOM/L2-approximated coverage, not raw
book fills (P1.3 deferred). `ChangepointActor`'s SCREENING classification has
a DIFFERENT root cause: (1) the owner-locked policy decision that this
feature must never promote a strategy on its own Cribado PnL/WR, and (2)
cold-start/warmup posterior divergence — the BOCPD posterior has long memory,
so a chunked Cribado cache build (14-day warmup per chunk) restarts the
posterior cold at each chunk boundary, producing `changepoint_*` values that
can differ from a fresh Replay Nautilus over a different window. Both reasons
independently justify keeping it out of `is_promotable` until validated like
any other SCREENING-tier actor (a fresh Replay Nautilus, never the Cribado
PnL/WR).

Test: `test_changepoint_only_validated_plan_is_not_promotable` in
`backend_nautilus/tests/test_actor_planner.py` (mirrors
`test_depth_only_validated_plan_is_not_promotable`).

### D2 — Gap / degraded-delta policy: coerce to `0.0`, not skip

`ChangepointActor.on_bar` reads `delta_{tf}` from the registry. When the
value is missing (`None`, cold start / gap), non-numeric, or non-finite
(`NaN`/`inf`), the actor coerces it to a neutral `0.0` observation and still
calls `detector.update()` — it never skips the update.

**Decision (locked)**: KEEP the coerce-to-`0.0` behavior. This is a
DELIBERATE, deterministic design choice, not a silent data-quality
workaround:

- Skipping the update on a gap would desync the run-length count across
  timeframes (one TF's `n_obs` would drift out of step with wall-clock/sim-
  time bars elapsed, breaking the "update every bar" contract that the
  publish-throttle-never-alters-posterior guarantee depends on).
- `0.0` is the least-surprising neutral value for a delta-based observation
  (no net buy/sell pressure) and keeps the recursion well-defined without
  branching on data quality inside the math itself (`changepoint.py` stays
  branch-free on data quality; only the actor seam degrades).
- The guard is now also robust to non-numeric registry values (not just
  `None`/`NaN`/`inf`): `float(delta_val)` is wrapped in a `try/except
  (TypeError, ValueError)` before the `math.isfinite` check, so a stray
  non-numeric registry value can no longer raise inside `on_bar` (Judgment-Day
  Round 1, leve L2).

Test: `test_missing_delta_defaults_to_zero_not_crash` and
`test_nan_delta_does_not_poison_posterior` in
`backend_nautilus/tests/test_changepoint_actor.py`.

## Open Questions

- [ ] Exact closed-bar delta key name (`delta_{tf}` vs `delta_current_{tf}`) — confirm against
  `DeltaCalculator.get_all_indicators()` at apply; both `on_bar` handlers fire on the same bar
  event, DeltaActor first by registration order.
- [ ] `_gen_catalog.py` is named in the catalog header but absent from the tree; recent additions
  (trade_velocity, flow_ema) are hand-appended blocks — apply follows that precedent.
- [ ] `β0` scale vs raw-delta magnitude: weak prior self-calibrates post-warmup; confirm spike
  sensitivity empirically, treat defaults as spec-tunable.

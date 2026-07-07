# Proposal: Bayesian Online Changepoint Detection (BOCPD) OrderFlow Actor

## Intent

Order-flow regime transitions (accumulation→distribution, calm→volatility) are today
detected only through **fixed thresholds** and the macro 4h `MarketModeClassifier`. Fixed
thresholds are slow and brittle: they fire late, need per-regime tuning, and cannot express
"the flow distribution *just* broke." This change adds a **Bayesian Online Changepoint
Detection (BOCPD)** Nautilus actor to the **CANONICAL** engine (`backend_nautilus/`) that
maintains an online posterior over **run length** (time since the last regime break) on an
order-flow series and publishes, per timeframe, the probability that the order-flow
distribution just changed. This gives strategies an **adaptive, self-calibrating, early**
regime-break trigger that fixed thresholds cannot.

BOCPD is a **fast tick-level order-flow trigger** that strategies opt into — a second,
independent horizon from the macro classifier, not a replacement for it.

**Engine target: CANONICAL (`backend_nautilus/`) only. No LEGACY (`backend/`) code changes**
beyond the LLM-Generator catalog metadata needed to make the new keys selectable.

> **Honest complexity warning:** BOCPD is heavy math — a prior over the flow distribution, a
> hazard rate (prior probability of a changepoint at each step), a **run-length posterior**
> updated recursively every observation, and a **predictive distribution** used to weight that
> update. This is materially harder than the existing threshold indicators and carries real
> numerical-stability risk (see Risks). This is not a thin wrapper.

## Scope

### In Scope

- New actor `backend_nautilus/indicators/orderflow/changepoint_actor.py`, modeled on
  `DeltaActor` (`backend_nautilus/indicators/orderflow/delta_actor.py`); base
  `BaseAccumulatorActor` or `Actor` directly.
- Online BOCPD algorithm: prior, hazard rate, run-length posterior, predictive distribution,
  updated recursively per observation with sim-time only (`tick.ts_event // 1_000_000`).
- Consumes **one** existing order-flow stream (candidate producers: `DeltaActor`,
  `CVDActor`, or `TradeVelocityActor`) — the exact input series is a spec-phase decision.
- New per-TF registry keys `changepoint_*` (e.g. `changepoint_prob_{tf}`,
  `changepoint_detected_{tf}`, `changepoint_run_length_{tf}`) published via the actor's
  `RegistryAdapter` (`self._registry.set(key, val)`); throttled-publish idiom per
  `vwap_actor.py:164` (sim-ms delta comparison).
- Planner wiring: add a `("changepoint_",)` prefix branch in
  `backend_nautilus/backtest/actor_planner.py` `_actors_for_ref()` (~L400-468) and add the
  actor to `FULL_ACTOR_ORDER` (~L38-64) — REQUIRED or STRICT mode BLOCKS referencing YAMLs.
- LLM-Generator catalog entries in `backend/llm/semantic_catalog.yaml` (via `_gen_catalog.py`
  path — confirm in spec) so the keys are strategy-selectable.
- YAML usage: `indicator: changepoint_detected` + `timeframe: 5m` → `changepoint_detected_5m`.
- **REQUIRED determinism test** (`backend_nautilus/tests/`) proving bit-exact output across
  identical runs; any wall-clock leak fails it.
- Actor-parity + numerical-stability unit tests (underflow, run-length truncation, warmup→None).

### Out of Scope (explicit non-goals — owner-locked)

- **NO coupling to `MarketModeClassifier`.** `backend_nautilus/signals/market_mode.py` is NOT
  touched. Zero coupling to the macro context/permissions gate.
- **NOT feeding the classifier** and **NOT replacing the classifier** — both explicitly
  rejected for this change (a future change may revisit *feeding*).
- **NOT multi-symbol** — BTCUSDT only.
- **NOT multi-input** — a single order-flow input series first.
- **NO paper/real promotion by its own PnL/WR.** SCREENING-tier only initially (like the ported
  Depth 3.2 detectors): Cribado / signal-generation use only.
- No collision with existing `regime_5m/15m/1h` keys (those are `AggressiveOrderTracker`
  activity labels, unrelated) — new keys use the `changepoint_` prefix exclusively.

## Capabilities

### New Capabilities

- `changepoint-detection`: online Bayesian changepoint detection over an order-flow series,
  publishing per-TF regime-break probability / detection / run-length registry keys as
  SCREENING-tier YAML strategy conditions. Becomes
  `openspec/changes/changepoint-bocpd-orderflow/specs/changepoint-detection/spec.md`.

### Modified Capabilities

- None. (No existing spec-level behavior changes; `MarketModeClassifier` contract is untouched.)

## Approach

Additive, single canonical engine, strict TDD, sim-time only. A new BOCPD calculator (pure,
testable, no I/O) implements the recursive run-length posterior update; a thin Nautilus `Actor`
seam subscribes to the chosen order-flow producer's output (per-tick and/or per-TF bar close),
feeds observations into the calculator, and publishes `changepoint_*` keys through
`RegistryAdapter` with a sim-ms throttle. Numerical stability is handled in the calculator
(log-space or normalized posterior; run-length truncation with mass renormalization). Planner
wiring registers the prefix and actor order so STRICT mode admits referencing strategies.

## Affected Areas

| Area | Impact | Description |
| ---- | ------ | ----------- |
| `backend_nautilus/indicators/orderflow/changepoint_actor.py` | New | BOCPD calculator + Nautilus Actor seam |
| `backend_nautilus/backtest/actor_planner.py` | Modified | `FULL_ACTOR_ORDER` +1; `_actors_for_ref()` adds `("changepoint_",)` prefix |
| `backend_nautilus/tests/test_changepoint_*.py` | New | Actor parity, numerical stability, determinism |
| `backend/llm/semantic_catalog.yaml` | Modified (path TBD) | Catalog metadata for new keys (via `_gen_catalog.py`) |
| `docs/BACKTEST_INDICATOR_TIERS.md` | Modified | New SCREENING-tier `changepoint_*` rows |
| `manual/INDICATOR_MODULES_3X.md` | Modified | BOCPD technical definition |

**Fidelity impact (per `openspec/config.yaml` rules.proposal):** CANONICAL engine only. Same
code path live and backtest — NO `if backtest_mode` branch in the algorithm. Single time source
= `tick.ts_event`; no `time.monotonic()`/`datetime.now()` in any pipeline-affecting path. Warmup
publishes `None`, not fabricated zeros. Adding the actor changes the Nautilus cache key hash →
intentional, documented cache rebuild. SCREENING-tier — Cribado PnL/WR never used to promote.

## Risks

| Risk | Likelihood | Mitigation |
| ---- | ---------- | ---------- |
| Run-length posterior numerical instability (underflow, mass leak) | High | Log-space or normalized posterior; run-length truncation with renormalization; explicit underflow tests |
| Determinism break / wall-clock leak | Blocker | REQUIRED determinism test + `test_no_wall_clock_backtest_paths` scan; sim-time only; `MissingSimTimeError` guard on any `now_ts_ms` path |
| Throttle-vs-fidelity: sim-ms throttle drops updates and diverges live vs backtest | High | Throttle only the *publish*, never the posterior update; update runs every observation; parity test live-vs-backtest |
| Per-tick cost of recursive posterior at high volatility | Medium | O(R) per update with truncated run-length R; cap R; per-tick perf smoke (250k trades) |
| Priors/hazard rate arbitrary → unverifiable edge | Medium | Lock defaults with rationale in spec; treat as INFORMATIONAL trigger, Replay-Nautilus validation only, never standalone driver |
| STRICT mode blocks referencing YAMLs if planner not wired | Medium | Planner prefix + `FULL_ACTOR_ORDER` update is in-scope, covered by `test_actor_planner.py` |
| Input-series choice (delta/cvd/velocity) drives signature behavior | Medium | Spec-phase decision; proposal locks "single input first," spec locks which |

## Rollback Plan

Fully additive and independently revertible. `git revert` of the actor file removes the
detector; the `actor_planner.py` change is a localized prefix + order-tuple addition whose revert
restores the prior actor count. Only durable side effect is an intentional Nautilus cache
rebuild. No data migrations, no schema changes, no indicator-contract renames, no
`MarketModeClassifier` touch — so reverting changes no live/paper behavior.

## Dependencies

- An existing order-flow producer actor (`DeltaActor` / `CVDActor` / `TradeVelocityActor`)
  already emitting the chosen input series in the canonical actor graph.
- `RegistryAdapter` flat-dict `set(key, val)` publish seam.
- `MissingSimTimeError` (`backend_nautilus/indicators/errors.py`) for the sim-time guard.
- LLM-Generator catalog generation path (`_gen_catalog.py`) — locate/confirm in spec.

## Success Criteria

- [ ] `changepoint_actor.py` publishes per-TF `changepoint_*` keys via `RegistryAdapter`;
      YAML `indicator + timeframe` resolves correctly; missing keys evaluate non-triggering.
- [ ] Determinism test passes: identical code+data+config → **bit-exact** output across runs.
- [ ] Numerical-stability tests pass: underflow, run-length truncation/renormalization,
      warmup → `None` (not zero).
- [ ] No wall-clock: no `time.time`/`time.monotonic`/`datetime.now` in new files;
      `MissingSimTimeError` on any `now_ts_ms=None` path.
- [ ] Planner: actor added to `FULL_ACTOR_ORDER`; `_actors_for_ref()` resolves `changepoint_`;
      `test_actor_planner.py` passes; STRICT mode admits referencing YAMLs.
- [ ] `MarketModeClassifier` / `market_mode.py` unchanged (zero coupling verified).
- [ ] SCREENING-tier documented; Cribado PnL/WR never used for promotion.

## Notes

- Owner-locked decisions (do NOT re-litigate): standalone complementary actor; no
  `MarketModeClassifier` coupling; feed/replace classifier out of scope; single input series
  first; SCREENING-tier only. This proposal locks the architecture and contracts; the spec
  phase settles the input-series choice, exact key names, prior/hazard defaults, and catalog path.
- No proposal question round was needed — the owner pre-locked the product decisions above.

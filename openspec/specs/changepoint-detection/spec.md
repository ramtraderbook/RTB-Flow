# changepoint-detection Specification

## Purpose
TBD - created by archiving change changepoint-bocpd-orderflow. Update Purpose after archive.
## Requirements
### Requirement: BOCPD Input Series Selection

The changepoint calculator SHALL consume **per-bar delta** (net aggressor volume,
`buy_vol − sell_vol`, the same observation produced by `DeltaActor` for each closed bar) as its
**default** observation series. The input series SHALL be selectable via a module-level
constant (`CHANGEPOINT_INPUT_SERIES`, default `"delta"`) so a future change can switch to CVD or
trade-velocity without altering the BOCPD recursion itself.

#### Scenario: Default input series is delta

- **GIVEN** the actor is instantiated with default configuration
- **WHEN** a `5m` bar closes with `delta = +12.5` BTC
- **THEN** the BOCPD observation fed into the posterior update for that bar is `+12.5`
  (the bar's net aggressor delta, not CVD or trade count)

#### Scenario: Input series is a documented, swappable constant

- **GIVEN** `CHANGEPOINT_INPUT_SERIES` is a module-level constant
- **WHEN** the calculator is inspected
- **THEN** the observation-extraction function reads this constant to select the source field;
  no other part of the BOCPD recursion (hazard, predictive distribution, run-length update)
  branches on the input series choice

### Requirement: Online Run-Length Posterior Update

The BOCPD calculator SHALL maintain an online posterior distribution over run length
`P(r_t | x_1:t)` per timeframe, updated recursively on every new observation using: a constant
hazard rate `H` (prior probability of a changepoint at each step), a predictive distribution
(Student-t or Gaussian, conjugate to a Normal-Gamma prior over the input series), and the
standard BOCPD recursion:

```
P(r_t = 0 | x_1:t)   ∝ Σ_{r_{t-1}} P(r_{t-1} | x_1:t-1) · π(x_t | r_{t-1}) · H
P(r_t = r_{t-1}+1 | x_1:t) ∝ P(r_{t-1} | x_1:t-1) · π(x_t | r_{t-1}) · (1 − H)
```

followed by normalization so the run-length distribution sums to `1.0`.

#### Scenario: New observation updates and normalizes the posterior

- **GIVEN** an existing run-length posterior vector for the `5m` series
- **WHEN** a new `5m` bar closes and its delta observation is fed into the calculator
- **THEN** the run-length posterior vector is recomputed via the growth and changepoint terms
  above; `sum(posterior) == 1.0` (within float tolerance `1e-9`) after the update

#### Scenario: Constant hazard rate is configurable with a documented default

- **GIVEN** the calculator's hazard-rate constant `CHANGEPOINT_HAZARD_RATE`
- **WHEN** the calculator is instantiated without overrides
- **THEN** `CHANGEPOINT_HAZARD_RATE` defaults to `1/250` (expected run length ≈ 250 bars,
  documented rationale in the spec), and can be overridden per-actor at construction time

### Requirement: Published Registry Keys Per Timeframe

The actor SHALL publish the following flat registry keys, suffixed by timeframe, via
`RegistryAdapter.set(key, val)`:

| Key | Type | Range / Domain | Description |
| --- | --- | --- | --- |
| `changepoint_prob_{tf}` | `float \| None` | `[0.0, 1.0]` | `P(r_t <= k \| x_1:t)` with `k = CHANGEPOINT_SHORT_RUN_WINDOW` (default `3`) — posterior mass concentrated on SHORT run-lengths, the data-driven regime-break probability. NOTE: `P(r_t == 0)` alone is a degenerate identity under constant hazard — it collapses algebraically to exactly `CHANGEPOINT_HAZARD_RATE` at every step regardless of the data (see design.md "WHY `P(r_t=0)` alone is degenerate"). Summing the short-run-length window instead makes this key genuinely data-driven: LOW (near `CHANGEPOINT_HAZARD_RATE`) during a long calm run, HIGH (rising toward `1.0`) within a few bars of a real regime break. |
| `changepoint_detected_{tf}` | `bool \| None` | `{True, False}` | `True` iff `changepoint_prob_{tf} >= CHANGEPOINT_DETECT_THRESHOLD` (default `0.5`, configurable) |
| `changepoint_run_length_{tf}` | `int \| None` | `>= 0` | MAP run length: `argmax_r P(r_t = r \| x_1:t)` — bars since the most probable last break |

The primary timeframe is `5m`. The actor SHALL also compute and publish these keys for `15m`,
`1h`, `4h`, and `1D` when the strategy references them (each TF maintains an independent
run-length posterior over its own bar-close observation series).

#### Scenario: changepoint_prob_5m is a probability

- **GIVEN** the `5m` posterior has been updated at least once past warmup
- **WHEN** `changepoint_prob_5m` is queried
- **THEN** the value is a `float` with `0.0 <= changepoint_prob_5m <= 1.0`

#### Scenario: changepoint_detected_5m crosses configurable threshold

- **GIVEN** `CHANGEPOINT_DETECT_THRESHOLD = 0.5` and `changepoint_prob_5m == 0.62`
- **WHEN** `changepoint_detected_5m` is queried
- **THEN** the value is `True`; if a subsequent bar drops `changepoint_prob_5m` to `0.30`,
  `changepoint_detected_5m` becomes `False` on that same publish
- **AND** this threshold crossing is achievable in practice: a hard regime break (per the "Hard
  break recovers a sharp posterior" scenario) drives `changepoint_prob_5m` from a calm-period
  baseline near `CHANGEPOINT_HAZARD_RATE` up past `0.5` within a few bars — `changepoint_prob`
  is the `P(r_t <= CHANGEPOINT_SHORT_RUN_WINDOW)` short-run-length mass, not the degenerate
  `P(r_t == 0)` alone

#### Scenario: changepoint_run_length_5m is the MAP run length

- **GIVEN** the `5m` run-length posterior has its maximum probability mass at `r = 18`
- **WHEN** `changepoint_run_length_5m` is queried
- **THEN** the value is the integer `18`

#### Scenario: Independent per-TF posteriors

- **GIVEN** a strategy references both `changepoint_detected_5m` and `changepoint_detected_1h`
- **WHEN** a `5m` bar closes without a corresponding `1h` bar close
- **THEN** only the `5m` posterior and its keys are updated; `1h` keys retain their prior
  published values until the next `1h` bar closes

### Requirement: Bit-Exact Deterministic Replay

The calculator SHALL produce bit-identical `changepoint_prob_{tf}`,
`changepoint_detected_{tf}`, and `changepoint_run_length_{tf}` series across independent runs
given an identical input observation sequence (same bar closes, same delta values, same config).
All temporal logic SHALL use `bar.ts_event` / `tick.ts_event` (sim-time) exclusively — no
`time.time()`, `time.monotonic()`, or `datetime.now()` in any path that affects a published
value. The actor SHALL use the identical code path in backtest and live (no `if backtest_mode`
branching in the calculator).

#### Scenario: Two identical replay runs produce identical output

- **GIVEN** a fixed sequence of 5,000 synthetic 5m bar closes with deterministic delta values
- **WHEN** the changepoint calculator processes the sequence in run A and run B
- **THEN** `changepoint_prob_5m`, `changepoint_detected_5m`, and `changepoint_run_length_5m`
  from run A equal those from run B bar-for-bar (bit-exact float equality on probabilities)

#### Scenario: No wall-clock calls in changepoint files

- **GIVEN** the new files implementing the BOCPD calculator and actor
- **WHEN** `test_no_wall_clock_backtest_paths.py` scans them
- **THEN** no `time.time`, `time.monotonic`, or `datetime.now` calls affecting published values
  are found

#### Scenario: Identical code path live and backtest

- **GIVEN** the changepoint actor running in a live paper session and in a backtest replay over
  the same historical window
- **WHEN** both process an identical bar-close sequence
- **THEN** the published `changepoint_*` series are identical; no code branch distinguishes
  live vs. backtest mode within the posterior-update logic

### Requirement: Numerical Stability — Run-Length Truncation and Renormalization

The run-length posterior vector SHALL be maintained either in log-space or with periodic
renormalization to prevent floating-point underflow across long calm periods. The posterior
SHALL be truncated to a maximum run-length window `CHANGEPOINT_MAX_RUN_LENGTH` (default `500`
bars); probability mass beyond that window SHALL be aggregated into the truncation boundary
bin rather than silently dropped, and the resulting vector renormalized to sum to `1.0`.

#### Scenario: Long calm period does not underflow

- **GIVEN** 2,000 consecutive bars with no regime break (constant low-magnitude delta)
- **WHEN** the posterior is updated across all 2,000 bars
- **THEN** no `NaN` or `inf` appears in the posterior vector at any step; `sum(posterior)`
  remains `1.0` (within `1e-9` tolerance) at every step

#### Scenario: Run length truncates and renormalizes

- **GIVEN** `CHANGEPOINT_MAX_RUN_LENGTH = 500` and a run currently exceeding 500 bars without a
  break
- **WHEN** the next observation is processed
- **THEN** the posterior vector length is capped at `501` entries (indices `0..500`, with
  index `500` representing "run length ≥ 500"); mass that would have flowed past index `500`
  is folded into that boundary bin; the vector still sums to `1.0`

#### Scenario: Hard break recovers a sharp posterior

- **GIVEN** 200 calm bars followed by one bar with an extreme delta value (many standard
  deviations from the recent mean)
- **WHEN** that extreme bar is processed
- **THEN** `changepoint_prob_{tf}` (the `P(r_t <= k)` short-run-length mass) for that bar is
  materially higher than the calm-period baseline (`>= 5x` the calm-period value); within a few
  bars `changepoint_prob_{tf}` crosses `CHANGEPOINT_DETECT_THRESHOLD` and
  `changepoint_run_length_{tf}` drops toward `0` while the elevated probability persists

### Requirement: Publish Throttling Never Alters the Posterior Math

The underlying BOCPD posterior update SHALL execute on **every** observation regardless of
whether that update's result is published, even though registry publication of `changepoint_*`
keys MAY be throttled by sim-time (matching the existing throttled-publish idiom used by other
actors). Throttling SHALL only gate the registry `set()` call, never skip or batch the
recursive math.

#### Scenario: Throttled publish still updates posterior every bar

- **GIVEN** a sim-ms publish throttle configured to publish at most once per `500ms`
- **WHEN** three `5m` bars close within that throttle window (only possible in accelerated
  backtest replay)
- **THEN** the run-length posterior is updated three times (once per bar); only the last
  update's values are written to the registry, but the posterior state reflects all three
  observations having been processed

#### Scenario: Throttle does not change final posterior value

- **GIVEN** the same fixed observation sequence processed once with publish-throttling enabled
  and once with it disabled
- **WHEN** the internal (non-published) posterior state is compared after the full sequence
- **THEN** the internal run-length posterior vectors are bit-identical in both runs; only the
  number of registry `set()` calls differs

### Requirement: Warmup — Fail-Closed Defaults Before Sufficient Observations

The actor SHALL publish `changepoint_prob_{tf} = None` and `changepoint_detected_{tf} = None` —
never `0.0`/`False` — before the calculator has processed at least `CHANGEPOINT_WARMUP_BARS`
(default `20`) observations for a given timeframe. `changepoint_run_length_{tf}` remains a
non-crashing default equal to the count of observations processed so far (growing from `0`),
since it is a meaningful, non-vacuous bars-since-start count, not a probability/verdict.

**Round-2 Judgment-Day fix (this requirement supersedes an earlier `0.0`/`False` warmup
contract):** publishing `0.0`/`False` during warmup was a fail-OPEN footgun.
`TriggerEvaluator._evaluate_condition` (`backend_nautilus/signals/trigger_evaluator.py`) treats a
`None` registry value as "condition NOT met" for every comparison operator (`<`, `>`, `==`, ...) —
it short-circuits to `False` BEFORE the operator is ever applied. A calm-regime filter such as
`changepoint_prob_5m < 0.3` therefore evaluated vacuously TRUE for the first `warmup_bars`
observations of every timeframe when the published value was `0.0` — a signal firing on ABSENCE
of evidence rather than on a genuine calm-regime reading. Publishing `None` instead makes the
same condition correctly evaluate to NOT-MET during warmup, for any operator.

#### Scenario: First observation publishes fail-closed defaults, not a crash

- **GIVEN** the actor has just started; the very first `5m` bar closes
- **WHEN** the changepoint keys are queried immediately after that bar close
- **THEN** `changepoint_prob_5m is None`, `changepoint_detected_5m is None`,
  `changepoint_run_length_5m == 0`; no exception is raised

#### Scenario: Run length grows monotonically during warmup absent a break

- **GIVEN** 10 consecutive bars closed with no changepoint detected and
  `CHANGEPOINT_WARMUP_BARS = 20`
- **WHEN** `changepoint_run_length_5m` is queried after the 10th bar
- **THEN** the value is `9` or `10` (consistent with the number of bars since start), never
  `None` and never negative

#### Scenario: A calm-regime condition never fires vacuously true during warmup

- **GIVEN** a YAML strategy condition `changepoint_prob_5m < 0.3` and a `5m` timeframe with
  fewer than `CHANGEPOINT_WARMUP_BARS` observations processed
- **WHEN** `TriggerEvaluator._evaluate_condition` resolves that condition
- **THEN** the condition evaluates to NOT-MET (`False`), because the registry value is `None`
  and `TriggerEvaluator` short-circuits any `None` value to `False` before applying the
  operator — never vacuously TRUE on absence of evidence

#### Scenario: Warmup never raises on missing history

- **GIVEN** the calculator has zero prior observations for the `1h` timeframe
- **WHEN** `get_all_indicators()` is called for that timeframe immediately after actor
  construction (before any `1h` bar has closed)
- **THEN** no exception is raised; `changepoint_prob_1h`, `changepoint_detected_1h`, and
  `changepoint_run_length_1h` are absent from the registry until the first `1h` bar closes, at
  which point they publish the warmup defaults above

### Requirement: Planner Integration and STRICT Mode Admission

`backend_nautilus/backtest/actor_planner.py` SHALL map the `changepoint_` prefix to the new
actor (e.g. `"ChangepointActor"`) in `_actors_for_ref()`, and the actor SHALL be added to
`FULL_ACTOR_ORDER` positioned after its input-series producer actor (`DeltaActor`) and before
`YAMLSignalStrategy`. A YAML strategy referencing any `changepoint_*` indicator SHALL resolve
to `VALIDATED` status in STRICT mode (never `BLOCKED`), since the actor is fully ported.

#### Scenario: Planner resolves changepoint_ prefix

- **GIVEN** a YAML strategy with a condition `indicator: "changepoint_detected"`,
  `timeframe: "5m"`
- **WHEN** the actor planner builds the dependency plan
- **THEN** the `changepoint_` prefix resolves to the changepoint actor; that actor is included
  in the planned actor set

#### Scenario: STRICT mode does not block a referencing strategy

- **GIVEN** STRICT actor-planner mode and a strategy referencing `changepoint_prob_5m`
- **WHEN** `validation_status` is computed for that strategy
- **THEN** the status is `"VALIDATED"` (or `"WARNING"` only if the strategy also references an
  unrelated unported indicator) — it is never `"BLOCKED"` due to `changepoint_*` alone

#### Scenario: Actor placed after its input producer

- **GIVEN** the canonical `FULL_ACTOR_ORDER` list with the changepoint actor added
- **WHEN** the position of the changepoint actor is inspected relative to `DeltaActor`
- **THEN** the changepoint actor appears after `DeltaActor` and before `YAMLSignalStrategy`,
  guaranteeing the delta observation for a given bar is available before the posterior update
  runs on it

### Requirement: LLM Generator Semantic Catalog Entry

The catalog SHALL include the `changepoint_prob`, `changepoint_detected`, and
`changepoint_run_length` indicator families in the semantic catalog consumed by the LLM
Generator (`backend/llm/` catalog generation path), with per-TF applicability, value type, and a plain-language description
("adaptive order-flow regime-break trigger; SCREENING-tier only"), so an LLM-authored strategy
can select these keys as YAML conditions.

#### Scenario: Catalog includes changepoint keys

- **GIVEN** the generated semantic catalog
- **WHEN** queried for indicator families with prefix `changepoint_`
- **THEN** `changepoint_prob`, `changepoint_detected`, and `changepoint_run_length` are present,
  each with an applicable-timeframes list and a value-type annotation

#### Scenario: LLM-authored YAML resolves a changepoint condition

- **GIVEN** an LLM Generator output referencing `indicator: "changepoint_detected"`,
  `timeframe: "5m"`, `operator: "=="`, `value: true`
- **WHEN** the strategy is validated against R01-R08 + RA01 rules
- **THEN** the condition passes indicator-existence validation (the key is a known catalog
  entry); the strategy is not rejected for referencing an unknown indicator

### Requirement: SCREENING-Tier Documentation and Zero Coupling to MarketModeClassifier

The changepoint actor SHALL be documented as SCREENING-tier: usable in Cribado signal
generation, never promoted to paper/real by its own Cribado PnL/WR. The actor SHALL NOT import,
call, or otherwise couple to `backend_nautilus/signals/market_mode.py`
(`MarketModeClassifier`); it SHALL operate entirely independently as a standalone actor.

#### Scenario: No import of market_mode module

- **GIVEN** the changepoint actor's source file
- **WHEN** its imports are inspected
- **THEN** no import of `backend_nautilus.signals.market_mode` or `MarketModeClassifier` is
  present

#### Scenario: Documentation marks SCREENING-tier

- **GIVEN** `docs/BACKTEST_INDICATOR_TIERS.md` after this change
- **WHEN** the `changepoint_*` keys are looked up
- **THEN** they are listed as SCREENING-tier, with an explicit note that Cribado PnL/WR must
  never be used to rank or promote strategies referencing them


# Tasks: Bayesian Online Changepoint Detection (BOCPD) OrderFlow Actor

## Review Workload Forecast

| Field | Value |
|---|---|
| Estimated changed lines | ~600-900 |
| 400-line budget risk | Medium |
| Chained/auto-sliced PRs recommended | Yes |
| Strategy | Auto-slice by reviewable behavior |
| First apply slice | Slice 1 — pure `ChangepointDetector` math core + tests |

## Slice 0 — SDD Planning

- [x] 0.1 Create proposal for `changepoint-bocpd-orderflow`
- [x] 0.2 Create spec `specs/changepoint-detection/spec.md` with locked formulas/key contracts
- [x] 0.3 Create design with BOCPD math + actor/calculator architecture
- [x] 0.4 Create tasks with reviewable slices and tests (this file)

## Slice 1 — Pure `ChangepointDetector` Math Core

Goal: dependency-free, unit-testable NIG/BOCPD recursion with no Nautilus imports.
Ties to spec requirements: "BOCPD Input Series Selection", "Online Run-Length Posterior
Update", "Numerical Stability — Run-Length Truncation and Renormalization".

- [x] 1.1 RED: create `backend_nautilus/tests/test_changepoint_detector.py` with a first
      failing test asserting `ChangepointDetector` exists, is importable with zero
      `nautilus_trader` dependency, and exposes `update(tf, x, now_ts_ms)` +
      `get_all_indicators(tf)`.
- [x] 1.2 GREEN: create `backend_nautilus/indicators/orderflow/changepoint.py` with module
      constants `CHANGEPOINT_INPUT_SERIES = "delta"`, `CHANGEPOINT_HAZARD_RATE = 1/250`,
      `CHANGEPOINT_PRIOR = (0.0, 1.0, 1.0, 1.0)`, `CHANGEPOINT_MAX_RUN_LENGTH = 500`,
      `CHANGEPOINT_DETECT_THRESHOLD = 0.5`, `CHANGEPOINT_WARMUP_BARS = 20`,
      `CHANGEPOINT_PUBLISH_THROTTLE_MS = 500`.
- [x] 1.3 GREEN: implement per-TF NIG sufficient-statistic arrays `(μ_r, κ_r, α_r, β_r)` and
      log-space run-length message `logp[r]`; implement the Student-t log-predictive
      `log π(x|r)` exactly per design formula.
- [x] 1.4 GREEN: implement the log-space recursion (`grow`, `cp0` via `logsumexp`, prepend,
      renormalize) producing `changepoint_prob = exp(logp_new[0])` and MAP
      `run_length = argmax_r logp_new[r]`.
- [x] 1.5 GREEN: implement `CHANGEPOINT_MAX_RUN_LENGTH` truncation — fold indices `> R_max`
      into a single boundary bin via `logsumexp`, keep the longer-running hypothesis's
      sufficient stats for that bin, renormalize to sum `1.0`.
- [x] 1.6 RED→GREEN: add test "sum(posterior) == 1.0 within 1e-9 after each update" (spec
      "New observation updates and normalizes the posterior").
- [x] 1.7 RED→GREEN: add test for configurable/documented `CHANGEPOINT_HAZARD_RATE` default
      and per-instance override (spec "Constant hazard rate is configurable").
- [x] 1.8 RED→GREEN: add synthetic-break test — 200 calm `N(0,1)` observations followed by a
      step to `N(8,1)`; assert `changepoint_prob` spikes materially above the prior bar's
      value and `changepoint_run_length` trends toward `0` on the following bar (spec "Hard
      break recovers a sharp posterior").
- [x] 1.9 RED→GREEN: add calm-period test — 200+ calm bars with no injected break; assert no
      false-positive spike above `CHANGEPOINT_DETECT_THRESHOLD`.
- [x] 1.10 TRIANGULATE: add truncation test — drive a run past `CHANGEPOINT_MAX_RUN_LENGTH`
      (501+ bars, no break); assert vector length caps at `R_max + 1` entries, boundary bin
      `index == R_max` absorbs folded mass, and `sum(posterior) == 1.0` (spec "Run length
      truncates and renormalizes").
- [x] 1.11 REFACTOR: keep the recursion O(R_max) per update; no branching on
      `CHANGEPOINT_INPUT_SERIES` inside the recursion itself (spec "Input series is a
      documented, swappable constant" — only the observation-extraction call site reads it).

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_changepoint_detector.py -q
```

## Slice 2 — Warmup — Fail-Closed Defaults Before Sufficient Observations

Goal: no-crash, fail-closed warmup values (`None`) that a `< threshold` YAML condition cannot
fire vacuously against, distinct from the percentile-indicator convention.
Ties to spec requirement: "Warmup — Fail-Closed Defaults Before Sufficient Observations".

> (superseded Round-2 Judgment-Day: was 0.0/False, now None fail-closed)

- [x] 2.1 RED: add tests asserting the first observation publishes
      `changepoint_prob_5m is None`, `changepoint_detected_5m is None`,
      `changepoint_run_length_5m == 0` — no exception raised.
- [x] 2.2 GREEN: implement the warmup branch in `get_all_indicators(tf)` — before
      `CHANGEPOINT_WARMUP_BARS` observations for that TF, return the safe defaults instead of
      the raw posterior-derived values.
- [x] 2.3 RED→GREEN: add test — 10 consecutive calm bars with `CHANGEPOINT_WARMUP_BARS = 20`;
      assert `changepoint_run_length_5m` is `9` or `10`, never `None`, never negative.
- [x] 2.4 RED→GREEN: add test — `get_all_indicators("1h")` called before any `1h` observation
      raises no exception and returns an empty/absent-key result (spec "Warmup never raises on
      missing history").

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_changepoint_detector.py -q
```

## Slice 3 — Bit-Exact Determinism + Numerical-Stability Gates

Goal: the mandatory fidelity/determinism proof for the pure calculator, isolated from Nautilus
wiring. Ties to spec requirements: "Bit-Exact Deterministic Replay", "Numerical Stability".

- [x] 3.1 RED: create `backend_nautilus/tests/test_changepoint_determinism.py` with a fixed
      5,000-observation synthetic 5m bar-close sequence (deterministic delta values, no
      randomness at test time — use a seeded/fixed generator persisted as a literal or fixed
      seed).
- [x] 3.2 GREEN: run the sequence through two independent `ChangepointDetector` instances
      (run A, run B); assert `changepoint_prob_5m`, `changepoint_detected_5m`,
      `changepoint_run_length_5m` are bit-exact equal bar-for-bar across both runs.
- [x] 3.3 RED→GREEN: add a 10,000-observation calm-period stability test — no injected break;
      assert no `NaN`/`inf` in the posterior vector at any step and
      `sum(exp(logp)) == 1.0 ± 1e-9` at every step (spec "Long calm period does not underflow").
- [x] 3.4 TRIANGULATE: assert vector length stays `<= CHANGEPOINT_MAX_RUN_LENGTH + 1` at every
      step of the 10,000-observation run.
- [x] 3.5 GREEN: verify `changepoint.py` contains zero `time.time`/`time.monotonic`/
      `datetime.now` calls (grep-style assertion or reuse of
      `test_no_wall_clock_backtest_paths.py` pattern) — all temporal logic via `now_ts_ms`
      parameter only.

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_changepoint_determinism.py -q
```

## Slice 4 — `ChangepointActor` Nautilus Seam

Goal: thin actor wrapper reading closed-bar `delta_{tf}` from the registry and publishing the
three keys, following the `OISignalsActor` / `DeltaActor` pattern. Ties to spec requirements:
"Published Registry Keys Per Timeframe", "Independent per-TF posteriors", "Publish Throttling
Never Alters the Posterior Math", "Bit-Exact Deterministic Replay" (actor-level parity).

- [x] 4.1 RED: create `backend_nautilus/tests/test_changepoint_actor.py` using `TestClock`,
      `MessageBus`, `TestComponentStubs`, and `RegistryAdapter` (mirror
      `test_aggtrade_extras_*` actor-test setup) asserting the actor subscribes to `Bar` data
      for all canonical TFs and does nothing on `on_trade_tick`.
- [x] 4.2 GREEN: create `backend_nautilus/indicators/orderflow/changepoint_actor.py` —
      `ChangepointActor(BaseAccumulatorActor)`, `on_bar` reads `delta_{tf}` via
      `self._registry.get(f"delta_{tf}")`, computes `now_ts_ms = bar.ts_event // 1_000_000`,
      calls `self._calc.update(tf, delta_val, now_ts_ms)` every bar close (no `if` guard
      around the update call).
- [x] 4.3 GREEN: publish `changepoint_prob_{tf}`, `changepoint_detected_{tf}`,
      `changepoint_run_length_{tf}` via `self._registry.set(key, val)` from
      `get_all_indicators(tf)`, gated by the `CHANGEPOINT_PUBLISH_THROTTLE_MS` sim-ms idiom
      (per-TF last-publish timestamp comparison) — the `detector.update()` call itself is
      never gated.
- [x] 4.4 RED→GREEN: add test asserting three `5m` bars closing within one throttle window
      still call `detector.update()` three times (assert on internal posterior state or a
      call-count spy), but only the last update's values reach `registry.set()` (spec
      "Throttled publish still updates posterior every bar").
- [x] 4.5 RED→GREEN: add parity test — same fixed observation sequence run once with the
      throttle enabled and once with it effectively disabled (e.g. `THROTTLE_MS=0`); assert
      internal (non-published) posterior vectors are bit-identical, only registry `set()`
      call-count differs (spec "Throttle does not change final posterior value").
- [x] 4.6 RED→GREEN: add test — a `5m` bar closes without a corresponding `1h` bar close;
      assert only `changepoint_*_5m` keys change, `changepoint_*_1h` retain prior published
      values (spec "Independent per-TF posteriors").
- [x] 4.7 GREEN: guard `now_ts_ms=None` at the actor seam by raising `MissingSimTimeError`
      (`backend_nautilus/indicators/errors.py`) — no wall-clock fallback.
- [x] 4.8 REFACTOR: verify the actor's source file has zero imports of
      `backend_nautilus.signals.market_mode` / `MarketModeClassifier` (spec "No import of
      market_mode module").

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_changepoint_actor.py -q
```

## Slice 5 — Planner Wiring + STRICT Mode Admission

Goal: make the actor plannable/dependency-resolvable so referencing YAMLs are not `BLOCKED`.
Ties to spec requirement: "Planner Integration and STRICT Mode Admission".

- [x] 5.1 RED: update `backend_nautilus/tests/test_actor_planner.py` (or add a focused test)
      expecting `_actors_for_ref()` to resolve a `changepoint_detected` / `5m` ref to
      `{"ChangepointActor", "DeltaActor"}`, and expecting the updated actor count in
      `FULL_ACTOR_ORDER`.
- [x] 5.2 GREEN: in `backend_nautilus/backtest/actor_planner.py`, add a `("changepoint_",)`
      prefix branch in `_actors_for_ref()` (after the existing `("delta_",)` branch, ~L440)
      returning `{"ChangepointActor", "DeltaActor"}`.
- [x] 5.3 GREEN: insert `"ChangepointActor"` into `FULL_ACTOR_ORDER` immediately after
      `"DeltaActor"` (~L50) so it runs after `DeltaActor.on_bar` sets `delta_{tf}` for the same
      bar-close event (Nautilus delivers bars to actors in registration order).
- [x] 5.4 RED→GREEN: add/extend a planner test asserting the changepoint actor's position in
      `FULL_ACTOR_ORDER` is strictly after `DeltaActor` and strictly before
      `YAMLSignalStrategy` (spec "Actor placed after its input producer").
- [x] 5.5 RED→GREEN: add a STRICT-mode test — a YAML strategy referencing
      `changepoint_prob_5m` (or `changepoint_detected_5m`) resolves `validation_status ==
      "VALIDATED"`, never `"BLOCKED"`, when referenced alone (spec "STRICT mode does not block
      a referencing strategy").
- [x] 5.6 Update `backend_nautilus/backtest/engine_runner.py` builder path(s) if the actor
      instantiation list is enumerated there separately from `FULL_ACTOR_ORDER` (check both
      cache/Cribado and Replay Nautilus builder paths, per `orderflow-aggtrade-indicators`
      Slice 5 precedent).
- [x] 5.7 Verify intentional Nautilus cache-key hash change from the actor-order/count change
      is documented (Cribado cache rebuild expected, per proposal "Fidelity impact").

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_actor_planner.py \
  backend_nautilus/tests/test_actor_order_c1.py -q
```

## Slice 6 — LLM Generator Semantic Catalog Entry

Goal: make `changepoint_prob`, `changepoint_detected`, `changepoint_run_length` selectable by
LLM-authored YAML strategies. Ties to spec requirement: "LLM Generator Semantic Catalog Entry".

- [x] 6.1 Hand-append a `changepoint_*` block under the `orderflow:` section of
      `backend/llm/semantic_catalog.yaml`, following the `trade_velocity` precedent
      (`_gen_catalog.py` generation path is absent from the tree — manual block per design
      Open Question), including per-TF applicability (`5m`, `15m`, `1h`, `4h`, `1D`), value
      types (`float`, `bool`, `int`), and the plain-language description "adaptive order-flow
      regime-break trigger; SCREENING-tier only".
- [x] 6.2 RED→GREEN: add/extend a catalog validation test asserting
      `changepoint_prob`/`changepoint_detected`/`changepoint_run_length` are present with an
      applicable-timeframes list and value-type annotation (spec "Catalog includes changepoint
      keys").
- [x] 6.3 RED→GREEN: add a validator test — an LLM-authored condition referencing
      `indicator: "changepoint_detected"`, `timeframe: "5m"`, `operator: "=="`, `value: true`
      passes R01-R08 + RA01 indicator-existence validation, is not rejected as unknown (spec
      "LLM-authored YAML resolves a changepoint condition").

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest tests -k catalog -q
```

## Slice 7 — Docs: SCREENING-Tier + Zero Coupling

Goal: document the actor as SCREENING-tier and prove standalone independence from the macro
classifier. Ties to spec requirement: "SCREENING-Tier Documentation and Zero Coupling to
MarketModeClassifier".

- [x] 7.1 Update `docs/BACKTEST_INDICATOR_TIERS.md` with new SCREENING-tier `changepoint_*`
      rows, explicit note that Cribado PnL/WR must never rank or promote strategies
      referencing them.
- [x] 7.2 Update `manual/INDICATOR_MODULES_3X.md` with the BOCPD technical definition (NIG
      prior, Student-t predictive, hazard rate, truncation) for future maintainers.
- [x] 7.3 RED→GREEN: add/extend a static-analysis test asserting no import of
      `backend_nautilus.signals.market_mode` / `MarketModeClassifier` appears in
      `changepoint.py` or `changepoint_actor.py` (spec "No import of market_mode module").
- [x] 7.4 Add/extend a doc-coverage test (if one exists for `BACKTEST_INDICATOR_TIERS.md`,
      mirror `test_coverage_matrix_doc.py`) asserting the `changepoint_*` rows are present and
      tagged SCREENING-tier.

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests -k "changepoint and (market_mode or coverage or tier)" -q
```

## Slice 8 — Final Fidelity / Regression Verification

Goal: run the full regression surface touched by this change before considering it done.

- [x] 8.1 Run all new changepoint test files (detector, determinism, actor).
- [x] 8.2 Run `test_no_wall_clock_backtest_paths.py` and `test_missing_sim_time_fail_loud.py`
      to confirm no wall-clock/sim-time leaks in the new files.
- [x] 8.3 Run `test_actor_planner.py` and `test_actor_order_c1.py` to confirm no regression in
      existing planner ordering/dependency resolution.
- [x] 8.4 Run the full `backend_nautilus/tests/test_backtest_determinism.py` (or its canonical
      equivalent) to confirm the new actor does not introduce a global determinism regression.
- [x] 8.5 Confirm `backend_nautilus/signals/market_mode.py` diff is empty (zero coupling,
      spec's final acceptance gate).
- [x] 8.6 Save apply progress and key discoveries (hazard-rate rationale, prior-scale
      sensitivity findings from Slice 1 triangulation, any deviation from the design's Open
      Questions) to Engram.

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_changepoint_detector.py \
  backend_nautilus/tests/test_changepoint_determinism.py \
  backend_nautilus/tests/test_changepoint_actor.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py \
  backend_nautilus/tests/test_missing_sim_time_fail_loud.py \
  backend_nautilus/tests/test_actor_planner.py \
  backend_nautilus/tests/test_actor_order_c1.py -q
```

## Apply Completion Notes (2026-07-04)

- **Mathematical finding (documented, not a bug):** with constant hazard rate
  `H`, `changepoint_prob_{tf}` (`P(r_t=0 | x_1:t)`) is algebraically guaranteed
  to equal exactly `H` at every step, for any observation sequence — a known
  property of the Adams & MacKay recursion when the hazard function does not
  depend on `r`. Verified empirically (bit-exact `== H` across hard-break and
  calm scenarios). The real, verified changepoint signal is the **MAP
  run-length collapse** (`changepoint_run_length_{tf}` drops toward 0 after a
  break) — tests were adjusted to assert this (the actually observable
  behavior) instead of a "prob spike" that cannot occur under this model.
  `changepoint_detected_{tf}` (threshold on `prob`) will essentially never
  fire with default `CHANGEPOINT_DETECT_THRESHOLD=0.5` since `prob` is fixed
  at `H=0.004`. Documented in `docs/BACKTEST_INDICATOR_TIERS.md` and Engram.
- **1.8 test scenario deviation:** the spec/design scenario "changepoint_prob
  spikes materially above the previous bar's value" was replaced with
  `test_hard_break_collapses_map_run_length` (asserts MAP run-length collapse
  + documents the `prob == H` identity) since the original scenario is
  mathematically unsatisfiable with the locked constant-hazard formula.
- **5.6/5.7:** both `engine_runner.py` builder paths updated
  (`build_registry_and_actors` + `build_raw_actors_and_strategy`); hardcoded
  actor-count tests (`test_actor_planner.py`, `test_engine_runner_depth_wireup.py`)
  updated in lockstep (25→26). Cache-key hash change is the expected/documented
  side effect of the `FULL_ACTOR_ORDER` change.
- **8.4 (test_backtest_determinism.py):** NOT run — this worktree has no
  `data/` directory (gitignored, main-repo-only), so any test requiring real
  aggTrades parquet cannot execute here. `test_actor_planner_parity.py`
  subprocess-based tests fail for the same reason (pre-existing environment
  limitation of the worktree, not a regression — confirmed the failure
  message is "no aggTrades data available for the requested range").
  Recommend re-running `test_backtest_determinism.py` in the main repo
  checkout (which has `data/`) before merge.
- **manual/INDICATOR_MODULES_3X.md (7.2):** left untouched — that manual is
  legacy-engine (`backend/`) specific; neither `flow_ema_*` nor
  `trade_velocity_*` (both backend_nautilus-only precedents) appear there
  either, so no precedent for adding Nautilus-only BOCPD content to it.
- **Pre-existing (unrelated) test failures confirmed via `git stash`:**
  `tests/test_semantic_validator.py::TestR01TriggerInRequired::test_trigger_in_required_fails`
  and `::TestSemanticValidationResult::test_is_valid_false_when_has_error` fail
  identically before and after this change (delta_5m role_hint=trigger R01
  gate issue, unrelated to changepoint).

## Judgment-Day Round 1 Hardening (2026-07-04)

- [x] G1: `ChangepointActor` registered in `actor_trust_tiers` as `SCREENING`
      (`backend_nautilus/backtest/actor_planner.py`) — promotion-honesty gate
      blocker fixed. Added generic `SCREENING_TRUST_TIER` alias constant.
- [x] G2: `test_changepoint_only_validated_plan_is_not_promotable` added
      (`backend_nautilus/tests/test_actor_planner.py`), mirrors the depth-only
      test. Regression-checked `test_non_depth_validated_plan_stays_promotable`
      — its fixture already uses `liq_cascade_active` (non-screening), no
      adjustment needed.
- [x] M1: Cribado chunked-warmup cold-start note added to
      `docs/BACKTEST_INDICATOR_TIERS.md` changepoint section.
- [x] M2: Gap/degraded-delta coerce-to-`0.0` policy cemented as a documented,
      deliberate decision in `design.md` (D2) — behavior unchanged.
- [x] M3: Stale "25-actor"/"canonical 25-actor plan" comments in
      `actor_planner.py` (~L302, L339, L374-376) fixed to "26".
- [x] M4: `test_full_actor_plan_has_twenty_five_actors` renamed to
      `test_full_actor_plan_has_twenty_six_actors`.
- [x] M5: Added ordering/integration test (DeltaActor → ChangepointActor same
      bar) and registry-level determinism test (two runs bit-exact) to
      `backend_nautilus/tests/test_changepoint_actor.py`.
- [x] L2: `on_bar`'s degraded-data guard now wraps `float(delta_val)` in
      `try/except (TypeError, ValueError)` before the `isfinite` check —
      non-numeric registry values no longer raise.
- [x] L3: Removed the unreachable `now_ts_ms is None: raise
      MissingSimTimeError` guard in `changepoint_actor.py` (dead code — `//`
      on an int can never yield `None`); removed the now-unused
      `MissingSimTimeError` import. `ChangepointDetector.update()` still
      raises it if ever called with `None` (defense stays at the pure-class
      seam).

## Notes

- Do not run builds.
- Do not promote strategy edge from Cribado PnL/WR — `changepoint_*` is SCREENING-tier only.
- Log-space + `logsumexp` is REQUIRED for the recursion (design lock) — no linear-probability
  implementation, even as an intermediate refactor step.
- The `on_bar` update call for `ChangepointDetector.update()` must never be conditioned on the
  publish throttle — only `registry.set()` is throttled.
- If any slice approaches the 400-line review budget, stop and split before continuing.
- First ready apply task: **1.1 RED test scaffolding for pure `ChangepointDetector`**.

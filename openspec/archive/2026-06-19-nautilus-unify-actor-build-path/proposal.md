# Proposal: nautilus-unify-actor-build-path

> Persisted also in engram: topic `sdd/nautilus-unify-actor-build-path/proposal`.
> Reads exploration: `sdd/nautilus-unify-actor-build-path/explore` (obs #1762) and
> `openspec/changes/nautilus-unify-actor-build-path/explore.md`.

## Intent

### Problem
The canonical Nautilus actor set (19 indicator actors) is instantiated in two
parallel, hand-maintained build sites that must stay byte-identical for actor
order:

- **Site 2 (backtest + cache)**: `build_raw_actors_and_strategy()` in
  `backend_nautilus/backtest/engine_runner.py:793` — feeds `BacktestEngine`,
  `run_backtest_nautilus.py`, and `build_cache_nautilus.py`.
- **Site 3 (live/paper)**: `_build_actors_and_strategy()` in
  `scripts/run_live_nautilus.py:1411` — feeds the live `TradingNode`.

Today there is **NO active drift** — both sites build the same 19 actors in the
same order. The genuine risk is structural and latent:

1. **Test-coverage gap (the real, present risk).** `test_actor_order_c1.py` has an
   S1 test (`test_actor_factories_subsequence_matches_full_actor_order`) that gates
   Site 2's `actor_factories` against the single source of truth `FULL_ACTOR_ORDER`
   (`backend_nautilus/backtest/actor_planner.py`). There is **no equivalent S2 gate
   for Site 3's `actors_list`**. A future actor #20 added to `FULL_ACTOR_ORDER` +
   Site 2 but forgotten in Site 3 would be a **silent live↔backtest divergence**,
   detected only at live deployment — directly violating the project's INVIOLABLE
   fidelity guarantee.
2. **Structural duplication.** Two ~180-line hand-maintained actor lists must be
   kept in lockstep manually, with no compiler/CI enforcement of the structural
   equivalence.

### Why now
The cache/backtest builder (`build_raw_actors_and_strategy`) was recently
parameterized and **already exposes `live_mode: bool = False`** wired into
`YAMLSignalStrategyConfig.live_mode`. This makes the structural unification much
smaller than originally scoped: the live builder can fold into the backtest
builder with a minimal additive change rather than a large refactor. Closing the
test gap is independent and carries zero live-code risk.

### Success looks like
- A CI gate fails RED if Site 3's live `actors_list` ever diverges from
  `FULL_ACTOR_ORDER` (symmetry with the existing S1 gate for Site 2).
- A single canonical actor-build implementation, with the live path as a thin
  wrapper, so future actor additions touch ONE list instead of two.
- ZERO cache invalidation, ZERO determinism change, ZERO fidelity regression
  (all existing parity/determinism gates stay green).
- The one intentional live↔backtest difference (`OITrackerActor` warmup seed)
  preserved explicitly and documented.

## Scope

### In scope
**PR1 — test-only gate (zero live-code blast radius)**
- Add `test_actors_list_subsequence_matches_full_actor_order` (the "S2" gate) to
  `backend_nautilus/tests/test_actor_order_c1.py`, mirroring the existing S1 test.
- It reads `run_live_nautilus.py` source, extracts the `actors_list` class-name
  order, and asserts it is a subsequence of `FULL_ACTOR_ORDER`.
- Changed file: `backend_nautilus/tests/test_actor_order_c1.py` only (~30 lines).

**PR2 — structural unification (touches live code)**
- Make `OITrackerActor` `date_from_ms` in `build_raw_actors_and_strategy()`
  conditional on the existing `live_mode` flag:
  `date_from_ms=0 if live_mode else replay_start_ms`.
- Thread `execution_mode` correctly into the unified builder so the live path
  keeps its CLI-supplied default (`nautilus_trade_fill`) while backtest keeps its
  `backtest_config`-derived default (`compat_fixed_slippage`).
- Convert `scripts/run_live_nautilus.py:_build_actors_and_strategy()` into a thin
  wrapper that delegates to `build_raw_actors_and_strategy(..., live_mode=True,
  actor_plan=None)` (live always builds all 19 actors; no dep-plan pruning).
- Changed files: `engine_runner.py`, `run_live_nautilus.py` (~80 lines).

### Out of scope (non-goals)
- **Site 1** (`build_registry_and_actors()`, the TestClock-stub in-process path used
  only by tests/A-B harnesses) — NOT unified here.
- Any change to `FULL_ACTOR_ORDER` content or actor ordering.
- Any change to the NautilusTrader engine internals (TRUSTED/UNTOUCHED).
- Any change to cache key derivation, `engine_order_hash`, `actor_plan_hash`, or
  `full_actor_plan()`.
- Approach C (a separate shared factory module à la `cache_build_core.py`) — heavier
  refactor, not warranted given the builder is already parameterized.
- Dependency-plan pruning for the live path (live stays full-19, `actor_plan=None`).

## Approach

### PR1 (test-only) — first, must be green before PR2
Mirror the S1 test pattern already present in `test_actor_order_c1.py`
(`test_actor_factories_subsequence_matches_full_actor_order`, lines 116-131):
1. Import `FULL_ACTOR_ORDER` from `actor_planner`.
2. Read `run_live_nautilus.py` source, extract the `actors_list` body via the
   existing `_extract_list_body` helper (already used by T1.12 at line 102).
3. Map the local variable names in `actors_list` to their actor class names
   (the live list uses instance vars like `vwap_actor`, not class names — the test
   must resolve class identity, e.g. by also extracting the instantiation lines or
   by asserting against a name map). Assert the resulting class-name order is a
   subsequence of `FULL_ACTOR_ORDER`.
4. Failure message symmetric with S1 (diverging order + expected subset).

This proves Site 3 parity at CI **before** the structural change touches it.

### PR2 (structural) — only after PR1 green
The backtest builder already accepts `live_mode` and forwards it to the strategy
config. Remaining changes:

1. **OITrackerActor warmup seed (the one intentional difference — preserve
   explicitly):** change line 860 from the unconditional
   `OITrackerActor(..., date_from_ms=replay_start_ms)` to
   `date_from_ms=0 if live_mode else replay_start_ms`, with a comment explaining:
   live seeds ALL OI history for warmup (`date_from_ms=0`, updates then arrive via
   the REST poller), backtest seeds from the replay start. This is the canonical
   behavior of both current sites — it is intentional, not a bug, and must be the
   ONLY behavioral branch on `live_mode` beyond logging/exec-mode.
2. **execution_mode threading:** the unified builder currently derives
   `execution_mode` from `getattr(backtest_config, "execution_mode",
   "compat_fixed_slippage")`. The live wrapper must guarantee the live config
   object carries the CLI-supplied `execution_mode` (default `nautilus_trade_fill`)
   so the native Sandbox fill path is preserved. Verify the live `sim_config`/
   `LiveConfig` already exposes `execution_mode`; if not, pass it through so the
   unified function reads the correct value. No live behavior change.
3. **`replay_start_ms` semantics:** the live builder passes `now_ms` as the
   start reference for `VWAPActor`/`VolumeProfileActor`/`VwapMultiperiodActor`/
   `PriceLevelsActor`/`FootprintActor`. The wrapper maps `now_ms → replay_start_ms`
   — same semantics, no behavior change.
4. **Thin wrapper:** `_build_actors_and_strategy()` becomes a delegating wrapper
   (preserve its signature for the single call site) that calls
   `build_raw_actors_and_strategy(..., live_mode=True, actor_plan=None,
   execution_mode-bearing config)` and returns `(actors_list, strategy)`.

### Rationale
- The builder is already `live_mode`-aware, so unification is additive and minimal
  — lowest-risk way to remove the duplication.
- Keeping `FULL_ACTOR_ORDER` untouched means `engine_order_hash` and
  `actor_plan_hash` are byte-stable → no cache rebuild, no operator impact.
- Sequencing PR1 → PR2 means the parity gate exists and is green BEFORE the live
  wiring is touched, so the structural change is proven safe rather than asserted.

## Acceptance criteria
1. PR1 adds `test_actors_list_subsequence_matches_full_actor_order` and it passes
   against the current live `actors_list`.
2. PR1 changes ONLY `test_actor_order_c1.py`. Zero live/runtime code touched.
3. PR2 preserves the `OITrackerActor` `date_from_ms` distinction explicitly via the
   `live_mode` branch (`0` live / `replay_start_ms` backtest).
4. PR2 keeps live `execution_mode` default = `nautilus_trade_fill`; backtest default
   = `compat_fixed_slippage` (no exec-path regression).
5. `FULL_ACTOR_ORDER` is unchanged → `engine_order_hash` and `actor_plan_hash`
   unchanged → ZERO cache invalidation (explicit, verifiable gate).
6. All gates green on the Nautilus venv
   (`C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe`):
   `test_actor_order_c1.py` (all + S1 + new S2), `test_backtest_determinism.py`,
   `test_actor_planner_parity.py`, `test_signal_parity.py`, `test_parity_real_day.py`.

## Delivery
- Strategy: auto-chain, stacked-to-main, 2 PRs.
- **PR1** base `master` (test-only).
- **PR2** base PR1 branch; PR2 does NOT merge until PR1 is green and merged.
- Conventional commits, no `Co-Authored-By` / AI attribution.

## Risks / open questions
- **execution_mode plumbing:** must confirm the live `sim_config`/`LiveConfig`
  exposes `execution_mode` so the unified builder reads the right default. If it
  does not, PR2 must thread it through (verify in design/spec). Low risk, but it is
  the one place a silent live exec-path regression could hide.
- **Test class-name resolution (PR1):** the live `actors_list` holds instance
  variables, not class names. The S2 test must resolve each var to its actor class
  (via the instantiation lines) to compare against `FULL_ACTOR_ORDER`. Mechanical
  but must mirror how S1/T1.12 extract names to avoid a false-green.
- **Removing vs. keeping the wrapper:** single call site means the wrapper could be
  deleted, but keeping a thin wrapper preserves the live module's local logging
  intent. Decision deferred to design; both satisfy the acceptance criteria.
```
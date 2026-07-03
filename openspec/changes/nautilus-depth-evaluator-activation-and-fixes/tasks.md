# Tasks: nautilus-depth-evaluator-activation-and-fixes

Strict TDD (Strict TDD ENABLED for `backend_nautilus/`). For every code task: write the failing
test FIRST, confirm it FAILS on current code, then implement until it passes. Conventional commits;
NEVER Co-Authored-By/AI attribution; NEVER build. One work-unit commit per behavior (tests with
the code they verify). Deliver as 4 stacked-to-main chained PRs, in order.

Test runners (single files only — broad `-k` hangs on Windows/git-bash):
- Nautilus: `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/<file> -v`
- Legacy: `python -m pytest backend/tests/<file> -v`

---

## PR1 — A1 + C4 + B5: activate depth in the evaluator (load-bearing; delta spec)

- [x] 1.1 (C4, RED) Add E2E test running a `module: depth` condition through
  `YAMLSignalStrategy.evaluate_strategy()` via the real bridge; assert it does NOT raise
  `BacktestInvalidStrategyError` and the depth condition evaluates. Confirm it FAILS on master.
  `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_backtest_depth_feed_e2e.py -v`
- [x] 1.2 (A1, RED) Add unit test in `test_registry_bridge.py`: bridge built with depth-active
  signal (plan has SCREENING actor) → `get_module("depth")` non-None; depth-inactive → None and
  active set == `{general, orderflow, technical}`. Confirm FAILS.
  `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_registry_bridge.py -v`
- [x] 1.3 (A1, GREEN) Make `RegistryBridge` depth-aware: select the depth-inclusive active-module
  set when a `depth_active` flag is passed (default False → precise-without-depth, byte-identical).
  Rerun 1.2.
- [x] 1.4 (A1, GREEN) Thread `depth_active = bool(plan.actor_trust_tiers)` from the active
  `ActorPlan` into every production bridge-construction site (`engine_runner.py` ~:854/861/1090;
  `yaml_signal_strategy.py` ~:124/267). Rerun 1.1 and 1.2 (both green).
  `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_backtest_depth_feed_e2e.py backend_nautilus/tests/test_registry_bridge.py -v`
- [x] 1.5 (A1, REGRESSION) Prove non-depth byte-identity: run/extend a determinism-or-parity test
  on a non-depth strategy; assert unchanged vs master.
  `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_registry_bridge.py -v`
- [x] 1.6 (B5, RED) Add guard test: plan with SCREENING depth actor + `--use-nautilus-cache` →
  clear abort before evaluation; non-depth plan + cache → unaffected. Confirm FAILS.
  `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_run_backtest_cache_guard.py -v`
- [x] 1.7 (B5, GREEN) Implement the fail-closed guard in the cache path
  (`run_backtest_nautilus.py` / `build_cache_nautilus.py` boundary). NO cache build. Rerun 1.6.
- [ ] 1.8 Update `specs/depth-evaluator-activation/spec.md` cross-refs if implementation reveals an
  additional bridge-construction site; open PR1 (watch 400-line budget → split B5 as PR1a if over).

## PR2 — B1: L2 recorder flush deque race (legacy backend)

- [x] 2.1 (B1, RED) Regression test in `backend/tests/`: simulate `on_depth()` appends during the
  `_flush_async` await at `maxlen` (hard cap); assert NO written-or-pending row is lost and the
  false comment's guarantee actually holds. Confirm FAILS on current code.
  `python -m pytest backend/tests/test_depth_l2_raw_recorder.py -v`
- [x] 2.2 (B1, GREEN) Make write→remove atomic w.r.t. eviction: remove exactly the written rows by
  batch identity/sequence (not popleft-by-count), OR swap to a fresh active buffer under a short
  lock before the async write. Correct the false comment at ~:340-343. Rerun 2.1.
- [ ] 2.3 Open PR2 (stacked on PR1). Verify no wall-clock introduced; O(1) append preserved.

## PR3 — B2 + B3: depth actor correctness + honesty (nautilus)

- [x] 3.1 (B2, RED) Test: empty-asks snapshot → `dom_best_ask` is None (not `{price:0.0,qty:0.0}`),
  one-time warning idiom. Confirm FAILS.
  `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_depth_actor.py -v`
- [x] 3.2 (B2, GREEN) In `depth_actor.py` ~:82 publish `dom_best_ask=None` (or omit) when asks is
  empty, mirroring the None-key + one-time-warning pattern. Rerun 3.1.
- [x] 3.3 (B3, RED) Independent-reference test in `test_walls_parity.py`: reimplement
  `_ref_thick_wall` WITHOUT the actor's logic (or add a dedicated adjacency mutation test); a
  gapped-bucket fixture (3 non-adjacent thick buckets) must make the un-fixed actor over-fire and
  the test catch it. Confirm FAILS on current code.
  `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_walls_parity.py -v`
- [x] 3.4 (B3, GREEN) In `wall_actor.py` `_detect_thick_wall` (~:102-116) reset `consecutive` when
  `abs(price - prev_price) != GROUP_SIZE` (enforce $100 adjacency). Rerun 3.3.
- [ ] 3.5 Open PR3 (stacked on PR2). Confirm determinism unchanged.

## PR4 — B4 + C1 + C2 + C3: planner honesty + hot-path hardening

- [x] 4.1 (B4, RED) Test: COMPAT (or non-VALIDATED) + a plan that lists depth keys does NOT
  silently drop depth without a hard signal (built, or fail-fast/loud-warn). Confirm FAILS.
  `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_run_backtest_nautilus.py -v`
- [x] 4.2 (B4, GREEN) At `run_backtest_nautilus.py` ~:1286 build depth actors when the plan lists
  them regardless of COMPAT, OR fail-fast/loud-warn — consistent with A1's depth-aware activation.
  Rerun 4.1.
- [x] 4.3 (C1, RED) Test: the L2 tap raising an exception does NOT skip the indicator-scheduler
  push + DOM broadcast for that event. Confirm FAILS.
  `python -m pytest backend/tests/test_main_l2_tap.py -v`
- [x] 4.4 (C1, GREEN) Wrap ONLY the L2 tap (`backend/main.py` ~:431-435) in try/except with
  rate-limited logging; keep O(1). Rerun 4.3.
- [x] 4.5 (C3, RED) Test: same-ms diffs land in sequence order (stable by `(timestamp, U, u, pu)`),
  not `timestamp` alone. Confirm FAILS.
  `python -m pytest backend/tests/test_depth_l2_raw_recorder.py -v`
- [x] 4.6 (C3, GREEN) Sort the diff parquet by `(timestamp, U, u, pu)` where present. Rerun 4.5.
- [x] 4.7 (C2) Reduce the per-checkpoint inline full-book sort cost (or move it off the WS hot
  path) if cheap; else keep the doc note and add a bounded-cost note. Record the chosen option in
  the PR body. If a behavior change, add a test asserting checkpoint output unchanged.
  Decision: no change — the existing `_checkpoint_row` docstring already correctly documents the
  O(n log n) cost (a prior "C5 honestidad" pass had already fixed an earlier O(1) overclaim); at
  the default `checkpoint_interval_s=1.0` and BTCUSDT's typical book depth this sort is µs-scale.
  No behavior change, no new test needed.
- [ ] 4.8 Open PR4 (stacked on PR3). Confirm no wall-clock in any backtest path; determinism green.

### Guard-uniformity follow-up (folded into PR4, not in original task list)

- [x] The B5 fail-closed cache/depth guard lived only in
  `run_backtest_nautilus.py::main()`. `run_batch_nautilus.py` and `benchmark_nautilus_cache.py`
  call `batch_evaluate_from_nautilus_cache` directly and bypassed it. Moved the check into
  `nautilus_cache_evaluator.py` itself (`_raise_if_depth_actors_required`, raising
  `NautilusCacheDepthUnsupportedError`) so it is enforced ONCE for every caller of
  `evaluate_from_nautilus_cache` / `batch_evaluate_from_nautilus_cache`. CLI's own early check
  stays in place (redundant but harmless).
  `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_run_backtest_cache_guard.py -v`

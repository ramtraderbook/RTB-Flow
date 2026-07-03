# Proposal: nautilus-depth-evaluator-activation-and-fixes

## Intent

A Round-2 multi-agent Judgment Day on the already-merged depth migration found that the
depth pipeline is **runtime-dead** plus a cluster of data-integrity / honesty defects. Every
finding below was empirically re-confirmed in code (file:line) before planning. This change
does not re-litigate findings — it plans the fixes.

**Problem (why now).** The depth actors (WALLS, STACKING, DOM, exhaustion) are planned and fed,
but a YAML strategy with a `module: depth` condition **aborts** with
`BacktestInvalidStrategyError`. The evaluator never activates depth: `RegistryBridge` is always
built with `mode="precise"` (`backend_nautilus/registry/bridge.py:40`,
`ACTIVE_MODULES["precise"] = {general, orderflow, technical}`), so
`trigger_evaluator.py:245/250` sees `get_module("depth") is None` and raises. The whole depth
migration is therefore unreachable from a strategy. A coverage gap in the E2E test
(`test_backtest_depth_feed_e2e.py`) hid this: no test ran a `module: depth` condition through
`YAMLSignalStrategy.evaluate_strategy()`.

**Success looks like.** A depth YAML condition evaluates end-to-end through the real bridge
without aborting; non-depth runs stay **byte-identical**; the L2 recorder cannot silently lose
diffs under backpressure; depth actors stop fabricating phantom values and stop over-firing on
gapped bucketed books; the planner is honest when depth is silently dropped; and hot-path live
processing is resilient to recorder faults. Every fix ships test-first (Strict TDD), each test
proven to FAIL on current master before the fix.

## Scope

### In scope

- **A1 (CRITICAL):** activate `depth` in `RegistryBridge` **by plan** — depth-active when the
  `ActorPlan` carries SCREENING depth actors (`plan.actor_trust_tiers` non-empty). Thread that
  signal into every production bridge-construction site (`engine_runner.py:861` and peers;
  `yaml_signal_strategy.py`). Non-depth runs remain precise-without-depth (byte-identical).
- **C4:** an E2E test that runs a `module: depth` condition through
  `YAMLSignalStrategy.evaluate_strategy()` via the real bridge — must FAIL on master.
- **B5 (fail-closed GUARD only, NOT a rebuild):** BLOCK `--use-nautilus-cache` with a clear
  error when the plan contains SCREENING depth actors, until a depth-aware cache exists.
- **B1:** fix the L2 recorder flush/deque eviction race (write→remove atomicity vs `maxlen`).
- **B2:** stop publishing a phantom `dom_best_ask={price:0.0}` when asks are empty.
- **B3:** enforce `$100` ($GROUP_SIZE) adjacency in thick-wall detection; give the parity test
  independent teeth (gapped-bucket fixture).
- **B4:** planner honesty when COMPAT / non-VALIDATED silently drops planned depth actors.
- **C1:** wrap ONLY the live L2 tap in try/except so a recorder fault can't skip
  scheduler-push + DOM broadcast.
- **C2:** reduce or bound the per-checkpoint inline full-book sort cost on the WS thread.
- **C3:** stable diff-parquet ordering by `(timestamp, U, u, pu)`, not `timestamp` alone.

### Out of scope (explicitly deferred — do NOT plan here)

- Cribado/cache **REBUILD** (bundled by user with indicator work; only the B5 fail-closed guard
  is in scope, not a depth-aware cache).
- P1.3 book-aware L2 fills; real-trading operativa; raw-L2 detectors; the persisted gap-marker
  row.

## Approach and rationale

**A1 depth-aware-by-plan (user-approved).** The plumbing already exists: `ACTIVE_MODULES` has a
`full` set that includes `depth`, `plan.actor_trust_tiers` is the authoritative SCREENING signal
(non-empty iff depth actors are planned), and `test_backtest_depth_feed_e2e.py` already derives
`depth_active = bool(plan.actor_trust_tiers)`. So we do NOT invent a new mode: we thread the
existing plan signal into bridge construction and select the depth-inclusive active-module set
only when depth actors are planned. This keeps the fidelity contract intact — when no depth actor
is planned, the bridge stays exactly `precise` and output is byte-identical.

**Fidelity invariants honored throughout.** No new wall-clock in any backtest decision/publish/
throttle/eviction path. B1/B2/B3 touch only data-shaping and eviction accounting on sim-time /
snapshot data. Determinism preserved: B3 adjacency and C3 stable sort make output MORE
deterministic, not less.

**Slicing rationale.** A1 is the load-bearing slice and needs a delta spec; it lands first so the
rest is verifiable against a live depth path. B1 is an isolated legacy-backend data-integrity fix.
B2+B3 are nautilus actor-correctness fixes that share the depth-actor surface. B4+C1+C2+C3 are
planner-honesty + hot-path hardening, lowest risk, last.

## Delivery: 4 chained PRs (stacked-to-main)

Each PR merges to `master` in order; each is independently reviewable and rollback-scoped.

### PR1 — A1 + C4 + B5: activate depth in the evaluator (load-bearing; has delta spec)

Changed files (expected):
- `backend_nautilus/registry/bridge.py` — depth-aware active-module selection by plan signal.
- `backend_nautilus/backtest/engine_runner.py` (~:854/861/1090) — thread `depth_active` from the
  plan into bridge construction.
- `backend_nautilus/signals/yaml_signal_strategy.py` (~:124/267) — same threading at its
  bridge-construction sites.
- `backend_nautilus/backtest/build_cache_nautilus.py` + `scripts/run_backtest_nautilus.py` — B5
  fail-closed guard blocking `--use-nautilus-cache` on a SCREENING-depth plan.
- `backend_nautilus/tests/test_registry_bridge.py` — depth-active-by-plan unit coverage.
- `backend_nautilus/tests/test_backtest_depth_feed_e2e.py` — C4 E2E depth-condition test.
- `backend_nautilus/tests/` — B5 guard test.

### PR2 — B1: L2 recorder flush deque race (legacy backend data integrity)

Changed files (expected):
- `backend/recorder/depth_l2_raw_recorder.py` (~:107-108, 327-347) — atomic write→remove by
  batch identity or buffer-swap-under-lock; correct the false comment at 340-343.
- `backend/tests/test_depth_l2_raw_recorder.py` (new/extended) — append-during-flush-at-maxlen
  regression test.

### PR3 — B2 + B3: depth actor correctness + honesty (nautilus)

Changed files (expected):
- `backend_nautilus/indicators/depth/depth_actor.py` (~:82) — empty-asks → `dom_best_ask=None`.
- `backend_nautilus/indicators/depth/wall_actor.py` (~:102-116) — `$100` adjacency reset in
  `_detect_thick_wall`.
- `backend_nautilus/tests/test_walls_parity.py` (~:93-104) — independent reference reimpl +
  gapped-bucket mutation test with teeth.
- `backend_nautilus/tests/` — B2 empty-ask unit test.

### PR4 — B4 + C1 + C2 + C3: planner honesty + hot-path hardening

Changed files (expected):
- `scripts/run_backtest_nautilus.py` (~:1286) — build depth actors when the plan lists them, or
  fail-fast/loud-warn in COMPAT; consistent with A1.
- `backend/main.py` (~:431-435) — wrap ONLY the L2 tap in rate-limited try/except.
- `backend/recorder/depth_l2_raw_recorder.py` — C2 bounded/off-hot-path checkpoint sort; C3
  stable diff sort `(timestamp, U, u, pu)`.
- corresponding tests in `backend/tests/` and `backend_nautilus/tests/`.

## Review Workload Forecast

- **Chained PRs recommended: Yes** (stacked-to-main, chosen).
- **400-line budget risk: Medium-High.** PR1 crosses multiple files (bridge + 2 runner sites +
  guard + 2 tests) and is the largest; individual PRs are expected to stay reviewable in ≤60 min,
  but PR1 should be watched against the 400-line budget and split further (guard vs activation) if
  it exceeds it.
- **Decision needed before apply: Yes** — confirm PR1 changed-line budget at `sdd-tasks`/apply
  handoff; if PR1 > 400 lines, split B5 guard into its own stacked PR (PR1a).
- Delivery strategy: stacked-to-main chained PRs; each PR carries its own tests (work-unit
  commits, tests with the behavior they verify).

## Risks / open questions

- **Byte-identical guarantee (A1):** must be proven by a determinism/parity run on a non-depth
  strategy before merging PR1 — the risk is an accidental behavior change in the default path.
- **B4 vs A1 consistency:** the COMPAT decision (build depth vs fail-loud) must match A1's
  depth-aware activation; picking "silently drop" is not acceptable.
- **PR1 line budget** (see forecast) may force a PR1a/PR1b split.

### Noted follow-ups (record only — do NOT fix in this change)

- **exhaustion_signal enum mismatch:** `exit_manager` expects `ABOVE`/`BELOW`, the actor emits
  `FAST_MOVE_UP`/`FAST_MOVE_DOWN`. Pre-existing; affects exits, not screening.
- **`coverage_matrix.py` stale:** still lists depth as unsupported; needs a doc/coverage refresh
  once A1 lands.
- **`test_stacking_parity` shares `BucketDeltaTracker`:** documented/mitigated; independent
  reference would harden it (same class of issue as B3).
- **Cribado depth-aware cache rebuild:** deferred by the user, bundled with indicator work; B5 is
  only the fail-closed guard in the meantime.

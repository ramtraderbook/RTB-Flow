# Tasks — Nautilus Depth Indicators for Screening (Módulo 3.2 Port, Slice 1) — CORRECTED

**Change ID:** `nautilus-depth-indicators-screening`
**Phase:** tasks (WHAT, ordered, mechanical)
**Delivery strategy:** `auto-chain` (chained PRs; no single monolithic PR)
**Chain strategy:** `stacked-to-main`
**Supersedes:** the prior tasks.md (Engram #2298), which was built against the invalidated `OrderBookDepth10` design and is misaligned with the corrected design (#2297) / spec (#2296).
**Build order:** bottom-up per design D1-D6 (Quick path), groups 1-7 below.

> **Scope change vs prior tasks.md.** The corrected design DROPS `BookTrackerActor`, `BaseDepthActor` (dual-stream base), and `run_replay_loop` merge-sort trade-interleave plumbing (design D3/D4 — none of these earn their place on bucketed data; DOM is a pure single-stream aggregate). It ADDS a custom Nautilus data type (`BucketedDepthSnapshot`) that did not exist in the prior plan. Net effect: fewer, smaller task groups; the PR chain shrinks from 4 PRs to 3.

Every task lists: files touched, the spec/design requirement it satisfies, sequential vs parallel status, and a measurable done-criterion with the exact test command. Test runner throughout (repo-root venv — **not** `RTB-Flow-nautilus/.venv-nautilus`, that path is stale):

```
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/<file> -v
```

---

## PR1 rework decision (read before starting Group 1)

The prior `feat/nautilus-depth-screening-pr1` branch has two merged commits building the now-discarded path:

- `a5b616b` — `depth10_from_df()` converter → `OrderBookDepth10` (WRONG data type per finding #2300 / design D1).
- `42fdb0a` — `load_depth()`/`iter_depth()` loader emitting `list[OrderBookDepth10]`.

**Recommendation: hard-reset the branch to the commit before `a5b616b`, then rebuild forward with new work-unit commits.** Rationale (per `chained-pr` skill's "treat polluted diffs as base bugs: retarget or rebase" and `work-unit-commits`' "tell a story" rule):

- `depth10_from_df` and its test are being fully deleted, not patched — a "corrective" commit stacked on top would net-delete ~all of commit `a5b616b`'s content anyway. A stacked fix commit gives future readers a misleading breadcrumb of a broken approach with zero retained value (the mismatch is already durably documented in Engram finding #2300, not lost by resetting the branch).
- The loader (`42fdb0a`) is **largely reusable** in shape (streaming generator + sorted-materialization pattern) but its return type and per-row conversion call must change from `OrderBookDepth10` to `BucketedDepthSnapshot` — this is naturally a fresh commit in the reset-and-rebuild flow, not a diff against the old commit.
- A hard reset keeps the eventual PR1 diff honest: it will show only the correct `BucketedDepthSnapshot` path, reviewable as one coherent work unit, instead of "add X, then delete X, then add Y".

**Action for `sdd-apply`:** `git checkout feat/nautilus-depth-screening-pr1 && git reset --hard <parent-of-a5b616b>` (verify the parent SHA first), then execute Group 1 tasks below as new commits on that branch. If the branch was already merged to a mainline/stacked target, coordinate the reset with whatever downstream ref points at it before force-pushing.

---

## Review Workload Forecast

- **Chained PRs recommended: Yes** — even with dropped scope (no BookTracker, no dual-stream base, no replay-loop merge-sort), the slice still spans a new custom data type + converter + loader + actor + wireup + hard-blocking parity tests + docs.
- **Re-estimated total lines:** ~350-500 (down from prior ~450-650 forecast). Breakdown: data type + its test ~110-140, converter rework ~90-110, loader rework ~70-90, converter/loader tests ~80-100, actor (single-stream, DOM transform inline) ~150-180, engine_runner/actor_planner wireup ~70-100 (smaller — no BookTracker factory step, no manual replay-loop merge-sort), parity+determinism+wall-clock-guard tests ~150-180, docs ~60-80.
- **Decision needed before apply: Yes, but scope shrank from 4 PRs to 3** — the removal of `BaseDepthActor`/`BookTrackerActor` collapses what was PR2+PR3 into a single actor PR.
- **Proposed PR boundary** (stacked-to-main — each PR merges to main in order):

| PR | Task groups | Files | Est. lines | Rationale |
|----|-------------|-------|-----------|-----------|
| **PR1 (rework)** | 1 (Custom data type) + 2 (Converter) + 3 (Loader) | `depth_data.py` (new), `catalog_helpers.py` (rework: remove `depth10_from_df`, add `bucketed_depth_from_df`), `data_loader.py` (rework), `test_depth_data.py`, `test_depth_converter.py`, `test_depth_loader.py` | ~350-400 | Data-in layer, independently testable round-trip (parquet → `BucketedDepthSnapshot` → catalog). No actor dependency. Replaces the discarded PR1. |
| **PR2** | 4 (DepthSnapshotActor) + 5 (engine_runner/actor_planner wireup) | `indicators/depth/__init__.py`, `depth_actor.py` (new), `engine_runner.py` (edit), `actor_planner.py` (edit) | ~250-300 | The one load-bearing novelty: single-stream actor consuming the custom data type + both drive-path wiring. Depends on PR1's type/converter/loader. |
| **PR3** | 6 (Parity/determinism/no-wall-clock tests) + 7 (Docs) | `test_dom_parity.py`, `test_dom_determinism.py`, extended `test_no_wall_clock_backtest_paths.py`, `docs/BACKTEST_INDICATOR_TIERS.md` | ~200-250 | Hard-blocking proof + trust-tier documentation. Depends on PR2's full pipeline existing. |

Each PR is a hard sequential dependency on the previous (bottom-up build order — not a parallelizable slice). Within PR1, tasks 1→2→3 are sequential (type before converter before loader). Within PR3, parity/determinism/no-wall-clock tests can run in parallel with each other; docs can start drafting once PR2 lands and finalize after the parity test's key names are locked.

---

## Group 1 — Custom data type (PR1)

### Task 1.1 — `BucketedDepthSnapshot(Data)` in `depth_data.py`

- **Satisfies:** spec "Bucketed Depth Data Type and Conversion"; design D1.
- **File (new):** `backend_nautilus/data/depth_data.py`.
- **Work:**
  - `from nautilus_trader.core.data import Data` (VERIFIED correct import per design — do NOT use the design's inline example's erroneous `model.data`; confirm against the installed package before writing).
  - `@customdataclass` decorator (confirmed present at `nautilus_trader/model/custom.py:31`) on `BucketedDepthSnapshot`, fields: `instrument_id: InstrumentId`, `bid_prices: list[float]`, `bid_qtys: list[float]`, `ask_prices: list[float]`, `ask_qtys: list[float]`, `mark_price: float`. `ts_event`/`ts_init` supplied by the decorator — do not redeclare them.
  - No truncation logic anywhere in this file — the type carries whatever bucket list length it's given (≤20/side, per spec).
- **Sequential.** No dependency (first task; independent of the PR1-rework branch reset except that it lands on the reset branch).
- **Done-criterion:** unit test `test_depth_data.py` — (a) construct a `BucketedDepthSnapshot` from fixture arrays and read back all fields unchanged; (b) `to_dict()`/`from_dict()` round-trip preserves all fields including `mark_price` and bucket lists; (c) `ts_event`/`ts_init` are set and readable per `@customdataclass` contract.
  ```
  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_depth_data.py -v
  ```

---

## Group 2 — Converter (PR1, rework)

### Task 2.1 — `bucketed_depth_from_df()` in `catalog_helpers.py`

- **Satisfies:** spec "Bucketed Depth Data Type and Conversion" (converter half); design D1 consequence ("prior PR1 converter must be discarded and reworked").
- **File (edit):** `backend_nautilus/data/catalog_helpers.py`.
- **Work:**
  - **Remove** `depth10_from_df()` and any `_book_orders_from_row`/`BookOrder`/`bid_counts`/`ask_counts` helper it introduced (the `OrderBookDepth10` truncation logic — no longer applicable; a "level" here is a bucket, not a raw rung, so there is nothing to truncate).
  - **Add** `bucketed_depth_from_df(row_or_df) -> BucketedDepthSnapshot | list[BucketedDepthSnapshot]`: reads `bid_price_0..19`/`bid_qty_0..19`/`ask_price_0..19`/`ask_qty_0..19`/`mark_price`/`timestamp` from a parquet row, carries every present bucket (up to 20/side) into the object verbatim — no dropping, no reordering.
  - Docstring/inline comment: source is `$100`-bucketed DOM aggregate data (not raw L2); cites finding #2300 and design D1.
- **Sequential.** Depends on Task 1.1 (`BucketedDepthSnapshot`).
- **Done-criterion:** `test_depth_converter.py` — (a) a fixture row with N bid / M ask buckets produces a `BucketedDepthSnapshot` whose `bid_prices`/`bid_qtys`/`ask_prices`/`ask_qtys` exactly match the row's columns in order, with no bucket dropped; (b) `mark_price` and `ts_event` are populated from the row; (c) a static/AST-level or `rg` check confirms `OrderBookDepth10` is not referenced anywhere in `catalog_helpers.py` (spec scenario "OrderBookDepth10 is never used for this data").
  ```
  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_depth_converter.py -v
  ```

---

## Group 3 — Loader (PR1, rework)

### Task 3.1 — `load_depth()` / `iter_depth()` in `data_loader.py`

- **Satisfies:** spec "Depth Loader Streaming"; design "Quick path" step 3.
- **File (edit):** `backend_nautilus/backtest/data_loader.py` — rework the prior `OrderBookDepth10`-typed functions from commit `42fdb0a` to emit `BucketedDepthSnapshot`; keep `_AVAILABILITY_SCHEMA_COLUMNS["depth_snapshots"]` and existing `load_depth_snapshots` untouched (schema-awareness stays scoped to this loader only).
- **Work:**
  - `iter_depth(symbol, start, end)` — generator streaming depth parquet rows for the date range, calling `bucketed_depth_from_df()` per row.
  - `load_depth(symbol, start, end) -> list[BucketedDepthSnapshot]` — materializes the generator into a list sorted by `ts_init`, suitable for `engine.add_data(...)`.
  - Missing-depth-file case: return an empty iterator/list, log a coverage note, do NOT raise (spec scenario "Missing depth data does not break trade replay").
- **Sequential.** Depends on Task 2.1 (`bucketed_depth_from_df`).
- **Done-criterion:** `test_depth_loader.py` — (a) depth+trades load for the same window, both non-empty and depth list sorted by `ts_init`; (b) a range with trades but no depth parquet returns an empty depth list without raising, and existing trade loading is unaffected.
  ```
  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_depth_loader.py -v
  ```

**PR1 gate:** all three test files (`test_depth_data.py`, `test_depth_converter.py`, `test_depth_loader.py`) green; `rg "OrderBookDepth10" backend_nautilus/data/catalog_helpers.py backend_nautilus/backtest/data_loader.py` returns zero matches; `git diff --stat` against the reset branch shows only the new/reworked depth files (no unrelated churn).

---

## Group 4 — `DepthSnapshotActor` (PR2)

### Task 4.1 — Single-stream actor with inline DOM transform

- **Satisfies:** spec "Single-Stream DOM Actor" + "DOM Registry Publication — 8 Recoverable Keys, 3 None-with-Warning"; fidelity spec "Depth Actor Same-Code-Path, Source-Dependent Coverage" + "No Silent Degradation for Unrecoverable or Excluded Depth Inputs"; design D2, D3, D4, D5.
- **Files (new):** `backend_nautilus/indicators/depth/__init__.py`, `backend_nautilus/indicators/depth/depth_actor.py`.
- **Work:**
  - `DepthSnapshotActor(Actor)` — extends Nautilus `Actor` directly. `on_start()`: `self.subscribe_data(DataType(BucketedDepthSnapshot))`. **No** `subscribe_trade_ticks`, **no** `BookTracker`/`register_listener` component (design D3/D4 — dropped in this slice).
  - `on_data(self, data: BucketedDepthSnapshot)`: runs the ported DOM aggregate transform (from `backend/indicators/depth/dom.py`, `_build_levels`/`GROUP_SIZE=100` aggregate path only — one import edit, no logic rewrite) directly on `data.bid_prices/bid_qtys/ask_prices/ask_qtys`.
  - Publish via `RegistryAdapter.set(k, v)`:
    - **8 recoverable keys** (real values): `dom_levels`, `dom_bid_total`, `dom_ask_total`, `dom_ratio`, `dom_imbalance_pct`, `dom_pressure`, `dom_mid_price` (sourced from `data.mark_price`, NOT a bucket-floor derivation), `dom_best_ask` (nearest ask bucket price+qty — bucket-granular; the price is the mid bucket floor, the qty is a real aggregate — document this asymmetry in a comment per design D2).
    - **3 unrecoverable keys**: `dom_best_bid`, `dom_spread`, `dom_spread_ticks` → `None`, with a **one-time** coverage warning on the first backtest snapshot (`depth(backtest): dom_best_bid/dom_spread/dom_spread_ticks unavailable from bucketed source → None (raw L2 not recorded)`).
  - Sim-time throttle: `now_s = data.ts_event / 1e9; if now_s - self._last_publish_s >= DEPTH_INDICATOR_THROTTLE_S: ...`. **No** `time.monotonic()`/`time.time()`/`datetime.now()` anywhere in this file — this is the fidelity-critical piece (do NOT port legacy `module.py:244`'s wall-clock throttle).
  - No `if backtest_mode:`/`if self._backtest_mode:` branch in the transform logic — the only sim-vs-live difference is the upstream data source (live raw WS book populates the actor's live-path equivalent with all 11 real keys; that live wiring is out of scope for this slice's backtest-only actor but the transform method itself must be source-agnostic).
- **Sequential.** Depends on Group 1-3 (needs `BucketedDepthSnapshot` + converter/loader for its test fixtures) but has no runtime dependency on any dropped `BaseDepthActor`/`BookTrackerActor` code.
- **Done-criterion:**
  - Test asserts the 8 recoverable keys are present and non-`None` after at least one `BucketedDepthSnapshot` processed; the 3 unrecoverable keys are `None` and the coverage warning fired exactly once across a multi-snapshot run (spec scenario "Strategy YAML resolves unrecoverable keys to None, not a phantom value").
  - A strategy-YAML-style registry read for `dom_imbalance_pct`/`dom_pressure` resolves without quarantine (spec scenario "Strategy YAML reads recoverable DOM keys in Cribado").
  - `rg "time\.monotonic|time\.time\(\)|datetime\.now" backend_nautilus/indicators/depth/depth_actor.py` returns zero matches.
  ```
  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_depth_actor.py -v
  ```

---

## Group 5 — `engine_runner.py` + `actor_planner.py` wireup (PR2)

### Task 5.1 — Wire `DepthSnapshotActor` into both drive paths

- **Satisfies:** design "Narrow edits" (engine_runner.py, actor_planner.py); design constraint "Canonical 22-actor plan intact."
- **Files (edit, narrow/append-only):** `backend_nautilus/backtest/engine_runner.py`, `backend_nautilus/registry/actor_planner.py`.
- **Work — `engine_runner.py`:**
  - When depth actors are requested, `engine.add_data(load_depth(...))` alongside the existing `engine.add_data(trade_ticks)` — native path only. `engine.add_data` sorts by `ts_init` and interleaves with trades/bars automatically (same mechanism already used for `trade_ticks_from_df(...)`, per design D1 rationale) — **no manual merge-sort or `run_replay_loop` changes needed** (design D4 consequence: dropped in this slice).
  - Factory: construct `DepthSnapshotActor` when depth is requested — no BookTracker/DOMActor two-step construction (single actor).
- **Work — `actor_planner.py`:**
  - `_actors_for_ref`: map `dom_*` prefix → `{DepthSnapshotActor}` (currently returns `set()` for depth — unsupported).
  - Gate inclusion on the strategy actually referencing `dom_*` keys (additive, not automatic).
  - Append the depth actor **after** the 22 canonical actors in actor order (order-independent).
  - Do NOT alter `FULL_ACTOR_ORDER`/`assert_full_canonical_plan` for non-depth builds — verify the existing 22-actor cache-build assertion still passes unchanged.
  - Surface `trust_tier: "SCREENING"` (or equivalent) metadata on depth-actor plan entries so downstream tooling never mistakes DOM for VALIDATED coverage.
- **Sequential.** Depends on Task 4.1 (`DepthSnapshotActor` must exist to be wired).
- **Done-criterion:**
  - New/extended test confirms a `dom_*`-referencing strategy plan includes `DepthSnapshotActor` with `trust_tier == "SCREENING"` metadata.
  - Existing canonical-plan test (`assert_full_canonical_plan` or equivalent) still asserts exactly 22 actors for a non-depth-referencing strategy — run the existing planner test suite to confirm no regression.
  - `rg "if.*backtest" backend_nautilus/backtest/engine_runner.py backend_nautilus/registry/actor_planner.py` shows no new branches added by this task outside sim-time/IO helpers.
  ```
  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_actor_planner.py backend_nautilus/tests/test_engine_runner*.py -v
  ```

**PR2 gate:** `test_depth_actor.py` + planner/engine_runner tests green; existing 22-actor canonical plan test unchanged/passing; no `if backtest` branch introduced outside time/IO helpers; no `BaseDepthActor`/`BookTrackerActor` symbols exist anywhere in the diff (`rg "BookTracker|BaseDepthActor" backend_nautilus/` returns zero matches, confirming the dropped-scope decision held).

---

## Group 6 — Parity + determinism + no-wall-clock tests (PR3)

### Task 6.1 — Structural DOM parity test (hard-blocking)

- **Satisfies:** spec "Structural DOM Parity on Real Data (Hard-Blocking)"; fidelity spec "Depth Structural Parity Gate (DOM), Real-Data Fixtures Only"; design D6.
- **File (new):** `backend_nautilus/tests/test_dom_parity.py`.
- **Scope statement (put this verbatim reasoning in the test docstring/comments):** because the ported calculator is copied near-verbatim from legacy, this test is a **structural port-preservation check**, not two independently-authored implementations converging by accident — BUT genuine independence still exists at the harness level: the reference side drives the **legacy `DOMProcessor` directly** (`update()`/`get_indicators()`), completely separate from the Nautilus `DepthSnapshotActor.on_data(...)` code path under test. Both run on the identical bucketed bytes from the same real parquet window. This satisfies `feedback_verify_final_outputs_not_just_artifacts` (open real outputs, don't compare two views of one path) and `feedback_verify_producer_not_just_consumer` (assert the actor actually **writes** the registry keys, not just that the calculator function returns the right numbers in isolation).
- **Work:**
  - Load one real depth parquet window (fixed short window, e.g. 1h) via `load_depth()` — **real recorded data, not synthetic** (spec scenario "Synthetic-only fixtures are rejected"; synthetic fixtures previously hid the raw-vs-bucketed mismatch per finding #2300).
  - Reconstruct `bids`/`asks` dicts from the same row's bucket columns (same shape the recorder split them into) — this is the reference-side input.
  - Reference: `legacy_dom.update(bids, asks)` → `legacy_dom.get_indicators()`. By idempotent rebucketing (design "corrected fact" section — re-feeding already-$100-aligned prices through `_build_levels` is a no-op), its aggregate keys are exact.
  - Under test: feed the same row as a `BucketedDepthSnapshot` through `DepthSnapshotActor.on_data(...)` (not the calculator function in isolation) so the registry-write boundary is exercised.
  - Assert:
    - The 8 recoverable keys match legacy exactly at every timestamp (`dom_mid_price` equals the row's `mark_price`; `dom_best_ask` matches the nearest-ask-bucket price+qty).
    - The 3 unrecoverable keys are `None` at every timestamp and the coverage warning fired at least once.
  - Structural mismatch on the 8, or a non-`None` value on any of the 3, is a hard fail naming the first divergent timestamp/bucket. Numeric-only float drift unrelated to structure is diagnostic-only, non-blocking.
- **Sequential.** Depends on Group 5 (full pipeline wired).
- **Done-criterion:** test passes on real data; a mutation test (intentionally altered bucket-size config on the Nautilus side) fails and names the first divergent timestamp/bucket (spec scenario "Structural mismatch fails the gate").
  ```
  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_dom_parity.py -v
  ```

### Task 6.2 — DOM determinism test

- **Satisfies:** spec "Depth Determinism"; design D5.
- **File (new):** `backend_nautilus/tests/test_dom_determinism.py`.
- **Work:** run the depth actor pipeline over the same fixed real parquet window twice; assert the full sequence of published DOM snapshots is bit-identical across runs, including the `None` values for the 3 unrecoverable keys.
- **Parallel with 6.1** (independent test files, same fixture data — can run concurrently once Group 5 lands).
- **Done-criterion:**
  ```
  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_dom_determinism.py -v
  ```

### Task 6.3 — Extend no-wall-clock guard

- **Satisfies:** fidelity spec "Depth Actor Same-Code-Path, Source-Dependent Coverage" scenario "No backtest branch in detector logic"; design D5 "No-wall-clock guard".
- **File (edit, append-only):** `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py` (or equivalent existing guard file).
- **Work:** add `depth_actor.py` and `depth_data.py` to the scanned file set; assert no `time.monotonic()`/`time.time()`/`datetime.now()` in compute paths (existing helper pattern, same as other actor families).
- **Parallel with 6.1/6.2** (independent, additive to existing guard).
- **Done-criterion:**
  ```
  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -v
  ```

---

## Group 7 — Docs (PR3)

### Task 7.1 — `docs/BACKTEST_INDICATOR_TIERS.md` update

- **Satisfies:** spec "Screening-Only Trust Tier Documentation"; fidelity spec "No Silent Degradation for Unrecoverable or Excluded Depth Inputs".
- **File (edit):** `docs/BACKTEST_INDICATOR_TIERS.md`.
- **Work:**
  - Add a Módulo 3.2 / DOM section: state the source is **$100-bucketed DOM aggregate data** (not raw L2) — cite finding #2300.
  - State the 8-recoverable/3-`None` key split explicitly, listing all 11 key names and which 3 resolve to `None` in backtest and why (needs raw best-bid/best-ask, not recorded).
  - Call out the `dom_best_ask` bucket-granularity caveat: its price is the mid bucket floor, not a true best-ask price; only its qty is a meaningful aggregate.
  - State `dom_*` keys are SCREENING-only, usable in Cribado, NOT valid for VALIDATED/paper/testnet/real promotion until P1.3 (book-aware fills) lands.
  - List excluded live-only components with their dependency and fallback contract: `ob_depth` (REST-polled deep OB), `wall_persistence`/`passive_level_tracker` (14-day SQLite history) — each states `None` + one-time visible coverage warning as the fallback, never a silent stub or bucket-floor-derived phantom value, matching the OI under-seeding precedent.
- **Parallel with Group 6** (docs-only; can draft once Group 5 lands, finalize key-name references after Group 6's parity test confirms the final key set).
- **Done-criterion:** manual review — a doc reader can look up `dom_imbalance_pct` and see "SCREENING-only" + bucketed-source note (spec scenario "Docs state SCREENING-only tier and the 8/3 key split"); each excluded component is listed with its live-only dependency + fallback contract (spec scenario "Excluded components documented with fallback").

**PR3 gate:** `test_dom_parity.py`, `test_dom_determinism.py`, extended no-wall-clock guard all green; docs updated and cross-referenced; full depth-related subset of the Nautilus test suite green as a final regression check:
```
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/ -k "depth or dom or wall_clock or actor_planner" -v
```

---

## Out-of-scope guardrails (verify NOT touched, per proposal/design)

- `ExecutionMode` (`config.py`), `run_backtest_nautilus.py` fail-fast (~line 1318), `yaml_signal_strategy.py` `NotImplementedError` (~line 316) — untouched by any task above. Spot-check with `git diff` before each PR gate.
- No cache-build (`build_cache_nautilus.py`) changes to auto-include the depth actor in the canonical 22-actor build — depth stays additive/gated (Task 5.1).
- No `BookTracker`, `BaseDepthActor`, or `run_replay_loop` merge-sort code introduced anywhere in this slice (design D3/D4 — explicitly dropped; verify via `rg` in each PR gate above).
- D7 program-level re-scope (which of the ~14 deferred detectors are feasible on bucketed data) is **not** a task in this tasks.md — it is a pending user decision recorded in Engram #2301 (raw-L2 capture proposed as a separate future change). Do not silently plan those slices as "mechanical repeats" of this one.

## Next step

`sdd-apply` — reset `feat/nautilus-depth-screening-pr1` per the "PR1 rework decision" section above, then implement PR1 (Groups 1-3) first; each subsequent PR depends on the previous landing on main (`stacked-to-main`, already decided). Do not re-ask for chain strategy.

# Design: Cribado Batch Parallelism (Capa 3 / B3 PR4)

**Status**: **IMPLEMENTED** — `backend_nautilus/backtest/nautilus_cache_parallel.py`
(`batch_evaluate_parallel`), with the bit-exactness gate live in
`backend_nautilus/tests/test_cribado_batch_parallel_equivalence.py`. The header
previously read "DESIGN ONLY — no implementation" long after the module landed.
Originally drafted on branch `perf/cribado-batch-parallel`.
**Non-negotiable requirement**: parallel results must be **bit-identical** to serial.

## Serial mechanics (verified in code)

`batch_evaluate_from_nautilus_cache` (`backend_nautilus/backtest/nautilus_cache_evaluator.py:1121`):

1. Guards (duplicates, `execution_mode`, fail-closed depth guard) run once for the whole batch.
2. `CacheStorage.load_range_strict` is called once for the whole batch and **streams** the range: it preflights coverage eagerly, then yields one validated `DayCache` at a time in chronological order. Each day is still decoded exactly ONCE and fanned out to every context (ADR-1) — what changed is that the range is no longer resident all at once.
3. One isolated `StrategyContext` per strategy (`_build_strategy_context`, ADR-2): own `RegistryAdapter`, `RegistryBridge`, `YAMLSignalStrategy`, `TradeSimulator`. **No shared mutable state across contexts** — the only shared objects are the decoded snapshot dicts, injected read-only with shallow-copy isolation (ADR-5).
4. Loop `for day (streamed, already chronological) → for snap (sorted by ts) → for ctx` (ADR-1: decode once, fan out). The day sort now lives inside `load_range_strict` rather than at the consumption site, so the chronological guarantee cross-day state depends on cannot be lost by a caller forgetting to sort.
5. Per-strategy state is **cross-day and cross-snapshot** (open position, `_daily_count`, equity curve, capital, `last_4h_boundary_ms`, pending context refresh). It is **never cross-strategy**: ctx A's outcome is a pure function of (its YAML, config, the snapshot stream). Confirmed: `_feed_snapshot` reads only `ctx` + snapshot values; no ctx reads another ctx.
6. `_finalize_strategy` per ctx → `(trades, metrics, strategy)` keyed by name.

## Architecture decisions

| Decision | Options | Choice + rationale |
|---|---|---|
| Partition axis | by strategy vs by day | **By strategy.** Per-strategy state is cross-day → day-partitioning would need serialize/merge of live position/counters/4h state (high-risk, exactly the `_feed_snapshot` drift class that caused the R2–R5 JD saga). Strategy-partitioning needs **zero merge logic**: each strategy runs whole-range in one worker, identical code path. |
| Worker body | new loop vs reuse | **Each worker calls the existing serial `batch_evaluate_from_nautilus_cache` on its strategy sublist, unchanged.** Bit-exactness inherited by construction. Cost: each worker re-runs cache load + guards (~W× decode); wall time still ≈ `D + (N/W)·E`. |
| IPC return | pickle strategy obj vs slim tuple | **Slim**: worker returns trades, metrics, equity curve and ordered `(side, timestamp)` signal fields. No `YAMLSignalStrategy` crosses the process boundary. The parent result view exposes `._sim.equity_curve` and just the `signals` fields the existing entry-observation serializer reads. |
| Pool pattern | ad-hoc vs mirror build CLI | Mirror `scripts/build_cache_nautilus.py`: module-level picklable worker fn, primitive-only args tuple, `Pool.imap_unordered`, spawn-safe lazy heavy imports. New module `backend_nautilus/backtest/nautilus_cache_parallel.py` (evaluator untouched). |
| Workers default | cpu-2 vs build-CLI default | `min(8, os.cpu_count() or 4)`, param `workers`; `workers=1` or `N < threshold` (default 16 strategies) → call serial function directly (byte-identical, no Pool). |

## Deterministic reassembly

- Partition = **contiguous chunks in input order** (`ceil(N/W)`), pure function of `(strategy_names, workers)`.
- `imap_unordered` completion order is nondeterministic → parent merges **by strategy_name key**, then rebuilds the result dict **re-inserted in original `strategy_names` order** so downstream dict iteration matches serial exactly. Progress logs may interleave; results never depend on completion order.
- Parent-level guards (duplicates, execution_mode, depth guard) run **once before partitioning** — one depth strategy aborts the whole batch, same as serial.

## Divergence sources & neutralization

| Source | Neutralization |
|---|---|
| Float accumulation order | Per-strategy accumulation only; order within a strategy = snapshot order (sorted by date/ts), identical in every worker. No cross-strategy reduction exists. |
| Dict iteration | Snapshot `values.items()` = pickle insertion order, identical per decode. Result dict re-ordered by input order. |
| Set iteration | `_warmup_days_seen` / `_warmup_degraded_dates` are `sorted(...)`. |
| RNG | None in the eval path (no `random`/`np.random` in evaluator/strategy/simulator screening lane). Equivalence test guards this empirically. |
| Shared-snapshot bleed | Serial fans one decoded snapshot to N ctxs; parallel to N/W. ADR-5 asserts read-only. If a latent mutation bleed existed, partitioning WOULD change results — the equivalence test is the detector. |
| Wall-clock | Metrics carry no timestamps (`_cache_stats` is clock-free); fidelity rule already bans wall-clock in the pipeline. |

## Windows spawn / picklability

Worker args: `(names_sublist, date_from, date_to, initial_capital, leverage, fees_pct, slippage_pct, strategies_dir, cache_dir_str, symbol, imbalance flags)` — primitives only. Worker fn module-level; heavy imports lazy inside body (pattern: `_build_chunk_worker`, `cache_build_core.py` docstring contract). `nautilus_batch_worker`'s YAML tmpdir outlives the Pool (inside its `with` block) — path strings pickle fine.

## Error handling

- Per-strategy INVALID / UNRELIABLE isolation already lives inside the serial function → unchanged.
- Worker-fatal (crash/exception): worker returns `(partition_label, error_traceback)` tuple (build-CLI pattern); parent **fails the whole batch loudly** (`RuntimeError` listing failed partitions) — mirrors serial fail-loud semantics; never returns partial results silently.

## File changes (planned, not in this PR)

| File | Action |
|---|---|
| `backend_nautilus/backtest/nautilus_cache_parallel.py` | Create — `batch_evaluate_parallel(...)`, `_partition_worker(...)`, `_SlimResult`. |
| `backend_nautilus/generator/nautilus_batch_worker.py` | Modify — call parallel entry (config-driven `workers`), consume slim tuple. |
| `backend_nautilus/tests/test_cribado_batch_parallel_equivalence.py` | Create — the fidelity gate. |
| `docs/NAUTILUS_BACKTESTER_USAGE.md` | Modify — document `workers`. |

## Fidelity test (the gate)

`test_cribado_batch_parallel_equivalence.py`, using existing synthetic DayCache fixtures (`test_cache_parity.py` helpers):

1. Build small cache (2–3 days), ≥5 strategies covering: trading, zero-signal, INVALID (bad exit module), UNRELIABLE-ish, duplicate-of-behavior.
2. Run serial `batch_evaluate_from_nautilus_cache` and parallel with `workers=2` **and** `workers=3` (partition-boundary invariance).
3. Assert **bit-exact** equality per strategy: compare the pickled `(trades, metrics, equity_curve)` and the pickled canonical entry ledger separately so memo sharing across independent exports doesn't affect the result. Require non-empty entry observations on the fixture and compare their sides, timestamps and order.
4. Assert result-dict key ORDER equals input order in both lanes.
5. Guard tests: duplicates raise pre-partition; depth strategy aborts whole batch pre-partition; worker-fatal → whole-batch RuntimeError.
6. Keep one real-`Pool` spawn test tiny (Windows spawn cost); logic tests run the worker fn in-process.

## Threat Matrix

Process-integration boundary = `multiprocessing.Pool` (spawn). All named rows N/A: no documentation-path classification, no git repo selection, no commit/push state, no PR commands. Spawn-specific adversarial case (applicable): non-picklable arg / worker import failure → expected behavior: fail-loud RuntimeError before any partial result; RED test = worker-fatal case in the equivalence suite.

## Risks (honest)

- **Memory/decode duplication** — ✅ **RESOLVED**: each worker used to load the full requested range (`load_range_strict`), ≈0.5–1.5 GB decoded per worker over 6 months. The follow-up named here (streaming per-day load) is now done: `load_range_strict` preflights the whole range eagerly, then **yields one validated day at a time**, so per-worker retention drops from O(range) to O(1) — in steady state ~2 days, since the loop variable holds day N while day N+1 decodes. Reproduce with `python scripts/measure_cache_range_memory.py`; reference run over 40 synthetic days × 288 snapshots × 400 keys: peak **534.8 MB → 30.4 MB** (17.6×), identical snapshots visited. Contract pinned by `backend_nautilus/tests/test_cache_range_streaming.py`. Capping workers is no longer the only mitigation.
  **One honest caveat — validation semantics are NOT fully unchanged.** Everything decidable from the raw stored payload (presence, key staleness, `schema_version`, `source`, snapshot-payload structure) is still checked eagerly for the whole range. But two gates that need the rebuilt `DayCache` — snapshot count/order and dead-day aliveness — now fire as each day streams in, so a bad day at position 170/176 aborts only after the earlier days were evaluated. Fail-closed (nothing is ever returned), no longer fail-fast; hoisting them would decode every day twice.
- **Latent shared-snapshot mutation** (ADR-5 assumption): would surface as serial↔parallel diff — the equivalence test is explicitly the detector; if it ever fires, fix the mutation, don't relax the test.
- Small batches lose to spawn overhead → serial fallback threshold.
- `verbose` output interleaving (cosmetic only).

## Open questions

- [ ] Threshold value for serial fallback (16? benchmark-driven).
- [ ] Whether `nautilus_batch_worker` exposes `workers` via run config UI or env only.

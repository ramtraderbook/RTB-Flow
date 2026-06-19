# Design — Unify Nautilus cache-build implementations

> ADR-style design for the 4-PR unification of `build_nautilus_cache()` (facade)
> and `scripts/build_cache_nautilus.py::_build_chunk()` (CLI) over a shared CORE.
> Reads: `proposal`, `explore`. Scope/non-goals are inherited from the proposal.

## 1. Architecture approach

**Pattern**: *Extract shared CORE + thin adapters* (proposal approach (a)), mirroring
the precedent already set by `cache.py` (key/storage policy is ALREADY shared; both
builders import `CacheStorage`/`CacheKey`/`resolve_nautilus_cache_context`). Everything
*around* that — date/chunk/warmup math, the report dataclass, `CacheKey` construction,
and the per-day replay loop — is duplicated and hand-synced. We collapse each duplicated
concern into ONE implementation; both builders become adapters that own only their I/O
shell (facade: sequential loop; CLI: argparse + multiprocessing dispatch).

**Layering** (bottom → top, no upward imports):

```
actor_planner / engine_runner / catalog_helpers   (engine primitives — untouched)
        │
cache.py            CacheKey/CacheStorage/CacheContext + NEW CacheKey.from_context()  [PR4]
        │
cache_build_core.py (NEW)  pure date/chunk/warmup math [PR1] · unified report base [PR2]
        │                  · replay_one_day() seam [PR3]
        ├──────────────┐
nautilus_cache.py     scripts/build_cache_nautilus.py
(facade adapter)      (CLI adapter: argparse + multiprocessing.Pool)
```

### CRITICAL constraint — where the CORE lives (multiprocessing)

The CLI dispatches chunks through `multiprocessing.Pool` with **Windows spawn** semantics:
`_build_chunk_worker` runs in a fresh interpreter that re-imports everything by module
path. Any shared function it calls transitively MUST be:

1. **Module-level** (no closures, no bound instance methods).
2. **Picklable by reference** (importable by its qualified name in the child).
3. **Free of circular import with `scripts.build_cache_nautilus`** — the CORE may NOT
   import anything from `scripts/`.

`cache.py` already satisfies (1)-(3) and is imported inside the worker today. But `cache.py`
is the canonical *key/storage contract* layer and is imported widely (evaluator, drivers,
coverage check). Piling engine-replay imports (`pandas`, `BacktestEngine`, `catalog_helpers`)
into it would bloat its import graph and risk import-time cost in every consumer.

**Decision: NEW module `backend_nautilus/backtest/cache_build_core.py`.**
- Lives under `backend_nautilus/backtest/` (same package as `cache.py`/`nautilus_cache.py`)
  → importable by qualified name from a spawned worker, no `scripts.` dependency.
- Holds: pure date/chunk/warmup functions (PR1), the shared report base (PR2), and the
  `replay_one_day()` seam (PR3). It imports *down* from `cache.py` only; never from `scripts/`.
- Heavy engine imports (pandas, nautilus, catalog_helpers) stay **lazy / inside the replay
  function body**, exactly as both builders do today — so importing `cache_build_core` for
  its pure functions (PR1/PR2 fast tests) never drags in nautilus_trader.
- **Rejected**: extending `cache.py` — over-couples the widely-imported contract layer to
  the replay/pandas graph. **Rejected**: placing CORE in `scripts/` — a spawned worker
  importing `backend_nautilus.*` that in turn imports `scripts.*` is the exact circular-
  import / pickling hazard the proposal flags.

`CacheKey.from_context()` (PR4) is the ONE exception: it belongs in `cache.py` because it
constructs the `cache.py`-owned `CacheKey` from the `cache.py`-owned `CacheContext` — adding
it to the contract layer keeps the factory next to the type it builds, and the worker already
imports `cache.py`.

---

## 2. PR1 — Shared date/chunk/warmup math

### Signatures (in `cache_build_core.py`)

```python
def enumerate_days(date_from: str, date_to: str) -> list[tuple[str, int]]:
    """Lista inclusiva de (YYYY-MM-DD, epoch_ms_UTC) para [date_from, date_to]."""

def chunk_with_warmup(
    days: list[tuple[str, int]],
    chunk_size: int,
    warmup: int,
    *,
    return_warmup_counts: bool = False,
) -> list[list[tuple[str, int]]] | tuple[list[list[tuple[str, int]]], list[int]]:
    """Parte `days` en chunks continuos, inyectando `warmup` dias lider en cada
    chunk EXCEPTO el primero (guard `i > 0`). Con return_warmup_counts=True
    devuelve tambien la cantidad de dias-warmup lider por chunk (0 para chunk 0,
    `warmup` para 1+). Fuente unica de verdad — ambos builders la llaman."""
```

These are byte-for-byte the CURRENT logic of CLI `_chunk_days`/`_parse_dates` and facade
`_dates` + the inline chunk loop (lines 308-321). The CLI `_chunk_days` return-shape (incl.
the `return_warmup_counts` flag and the `chunk_size <= 0 → [days],[0]` branch) is preserved
exactly because `test_chunk_warmup_boundary.py` asserts against it.

### How facade + CLI call them (back-compat re-exports are MANDATORY)

`test_chunk_warmup_boundary.py` does `from scripts.build_cache_nautilus import _chunk_days, _parse_dates`.
So the CLI keeps those names as **thin re-exports**, not deletions:

```python
# scripts/build_cache_nautilus.py
from backend_nautilus.backtest.cache_build_core import enumerate_days, chunk_with_warmup
_parse_dates = enumerate_days          # re-export: existing test import keeps working
_chunk_days = chunk_with_warmup        # re-export: same signature incl. return_warmup_counts
```

Facade replaces `_dates()` and the inline chunk loop (lines 299-321) with:
```python
from backend_nautilus.backtest.cache_build_core import enumerate_days, chunk_with_warmup
all_days = enumerate_days(date_from, date_to)
chunks, chunk_warmup_counts = chunk_with_warmup(all_days, chunk_days, warmup_days,
                                                return_warmup_counts=True)
```
Facade keeps `_dates = enumerate_days` re-export too (used internally; harmless to expose).

### Byte-identical-output confirmation
- `test_chunk_warmup_boundary.py` (4 tests, Fast tier) — unchanged, passes against the
  re-exported `_chunk_days`/`_parse_dates`. This proves the CLI math is identical.
- `test_nautilus_cache_build_report.py::test_build_nautilus_cache_excludes_warmup_days_from_report_counters`
  exercises the facade chunk loop end-to-end (mocked engine) and asserts the warmup boundary
  (chunk 0 cold, chunk 2 warmup-injected) — proves the facade now consumes the same math.

### Test plan (Fast)
- Reuse `test_chunk_warmup_boundary.py` as-is (re-export proof).
- ADD `test_cache_build_core_math.py`: assert `enumerate_days` ≡ old `_dates`/`_parse_dates`
  output, and `chunk_with_warmup(...) == _chunk_days(...)` for several (range, chunk, warmup)
  triples INCLUDING `chunk_size<=0`, `warmup=0`, and a chunk-longer-than-warmup case.
- Zero engine risk — pure date arithmetic.

---

## 3. PR2 — Unified report dataclass

### Decision: ONE shared base + TWO thin subclasses (keep both types)

`CacheBuildReport` (whole-range: has `days_attempted`) and `BuildChunkResult` (chunk-scoped:
no `days_attempted`) have a REAL semantic difference. We do NOT merge them into one type.
Instead, a shared base in `cache_build_core.py` owns the common shape + the 3-tuple protocol:

```python
# cache_build_core.py
@dataclass(eq=False)
class _BuildCountersBase:
    days_cached: int = 0
    total_ticks: int = 0
    elapsed_seconds: float = 0.0
    days_skipped_missing_parquet: int = 0    # CANONICAL name (spec-mandated)
    days_failed: int = 0
    errors: list[str] = field(default_factory=list)

    def __iter__(self): return iter((self.days_cached, self.total_ticks, self.elapsed_seconds))
    def __getitem__(self, i): return (self.days_cached, self.total_ticks, self.elapsed_seconds)[i]
    def __len__(self): return 3
    # __eq__ tuple/​self comparison stays per-subclass (different field sets).
```

- **Canonical counter name**: `days_skipped_missing_parquet` (already the spec name in
  `cache-resilience/spec.md` and already used by the facade). The CLI adopts it.
- **Back-compat alias for the CLI rename** (`BuildChunkResult.days_skipped_missing_data`
  → `days_skipped_missing_parquet`): add a property alias so any external caller / log
  parser referencing the old attribute still reads correctly:

```python
# scripts/build_cache_nautilus.py
@dataclass(eq=False)
class BuildChunkResult(_BuildCountersBase):
    @property
    def days_skipped_missing_data(self) -> int:        # back-compat read alias
        return self.days_skipped_missing_parquet
    def __eq__(self, other): ...  # unchanged semantics, now compares the canonical field
```
The alias is **read-only**; all internal writes inside `_build_chunk` switch to
`result.days_skipped_missing_parquet += 1`. `_build_chunk_worker`'s return tuple and `main()`'s
aggregation (`total_skipped_missing += result.days_skipped_missing_data`) switch to the
canonical name (worker tuple stays positional → no wire change).

- **Owner of the unified base**: `cache_build_core.py` owns `_BuildCountersBase`.
  `CacheBuildReport` stays defined in `nautilus_cache.py` (subclass adds `days_attempted` +
  `is_complete` over attempted) — keeps its current import path
  `from backend_nautilus.backtest.nautilus_cache import CacheBuildReport` (the existing test
  imports it there). `BuildChunkResult` stays in `scripts/build_cache_nautilus.py`.

### Test plan (Fast)
- `test_nautilus_cache_build_report.py` — unchanged (CacheBuildReport import path + field
  names + 3-tuple unpack all preserved).
- ADD `test_build_chunk_result_alias.py`: assert `BuildChunkResult(days_skipped_missing_parquet=2)`
  exposes `.days_skipped_missing_parquet == .days_skipped_missing_data == 2`, 3-tuple unpack
  intact, and `is_complete` reflects the canonical field.
- Additive diff; no in-repo string-parse consumer found (proposal open-question #1).

---

## 4. PR3 — Shared per-day replay loop + `clear_data()` fix (HIGHEST RISK)

### The seam: `replay_one_day()` — designed around the immutable engine

`nautilus_trader.BacktestEngine` is immutable / not monkeypatchable internally, so we make
the **seam a module-level function** that takes the already-built engine + day inputs and
performs exactly the add_data → sort → run → clear sequence. Tests inject behavior by
substituting a *fake engine object* (duck-typed) — no need to patch nautilus internals.

```python
# cache_build_core.py
@dataclass
class ReplayDayOutcome:
    ok: bool
    ticks: int
    error: Exception | None = None

def replay_one_day(
    *,
    engine,                 # duck-typed: needs add_data/sort_data/run/clear_data
    snapper,                # needs .clear(); snapshots read by caller after ok
    instrument,
    df,                     # pandas DataFrame already read+sorted by the caller
    trade_ticks_from_df,    # injected fn — keeps catalog_helpers import lazy + patchable
    bars_from_df,           # injected fn
) -> ReplayDayOutcome:
    """Reproduce UN dia en el engine ya construido. clear_data() SIEMPRE corre
    (finally) para que datos de un dia que lanzo excepcion NO contaminen el dia
    siguiente del mismo chunk. Determinismo INVIOLABLE."""
    ticks_n = len(df)
    try:
        engine.add_data(trade_ticks_from_df(df, instrument), sort=False)
        engine.add_data(bars_from_df(df, instrument), sort=False)
        engine.sort_data()
        snapper.clear()
        engine.run(streaming=True)
        return ReplayDayOutcome(ok=True, ticks=ticks_n)
    except Exception as exc:
        return ReplayDayOutcome(ok=False, ticks=ticks_n, error=exc)
    finally:
        engine.clear_data()        # ← THE FIX: try/finally on BOTH paths
```

**The fix**: the CLI currently calls `engine.clear_data()` *inside* `try` (line 379) — if
`engine.run()` raises mid-chunk, the next day's replay inherits stale engine data. The facade
already uses `finally` (line 440). The shared `replay_one_day` standardizes on `finally`, so
BOTH paths become correct AND byte-identical. The caller (facade loop / CLI `_build_chunk`)
keeps owning: parquet read, warmup-day gating, report counter updates, snapshot save — it
just delegates the engine sequence to `replay_one_day` and branches on `outcome.ok`.

`trade_ticks_from_df`/`bars_from_df` are passed as parameters so the existing patch seam
(`patch("backend_nautilus.data.catalog_helpers.trade_ticks_from_df", ...)`) in
`test_nautilus_cache_build_report.py` keeps working: the caller still resolves them from
`catalog_helpers` at call time and hands them in.

### Regression test capturing CURRENT behavior BEFORE the fix (no slow replay)

Design a **fake engine** that records data and *fails on a chosen day*, proving the
contamination delta WITHOUT a real Nautilus replay:

```python
# test_replay_clear_data_contamination.py  (NEW, Fast)
class FakeEngine:
    def __init__(self, fail_on_call: int):
        self.calls = 0
        self.live_data: list = []          # data NOT yet cleared
        self.snapshot_of_live_at_run: list[int] = []
    def add_data(self, data, sort=False): self.live_data.append(data)
    def sort_data(self): pass
    def run(self, streaming=True):
        self.calls += 1
        self.snapshot_of_live_at_run.append(len(self.live_data))
        if self.calls == self.fail_on_call: raise RuntimeError("boom")
    def clear_data(self): self.live_data.clear()
```
- **Captures current CLI behavior (try-based clear)**: a small helper `_replay_try_based()`
  that mirrors the OLD CLI body (clear inside try) → assert that after a day-1 failure, the
  day-2 `run()` sees `len(live_data) > expected` (contaminated, 2 days of data present).
- **Asserts the fix**: `replay_one_day()` (finally-based) → after a day-1 failure, day-2
  `run()` sees exactly one day's data (`clean`). The test asserts `current == contaminated`
  and `fixed == clean`, so it documents the bug AND locks the fix.
- Pure Python fakes — runs in milliseconds, no nautilus, no parquet.

### Acceptance (CHAIN-CLOSE ONLY — slow gates)
- `backend/tests/test_backtest_determinism.py` + `test_determinism_nautilus_fill.py` (~22 min):
  bit-exact determinism unchanged.
- `test_cache_parity.py` (~1 h): e2e cache-vs-fresh parity.
- Snapshot byte-diff: a fixed date range built pre-refactor vs post-refactor → identical
  `.pkl.gz` payloads for both builders.
These run only at chain close, not per-commit (repo Fast-tier convention).

---

## 5. PR4 — Explicit `CacheKey.from_context()` factory

### Signature (in `cache.py`, next to `CacheKey`)

```python
@dataclass(frozen=True)
class CacheKey:
    ...
    engine_order_hash: str = field(default_factory=_engine_order_hash)  # UNCHANGED

    @classmethod
    def from_context(cls, context: "CacheContext", date: str) -> "CacheKey":
        """Construye una CacheKey pasando engine_order_hash EXPLICITAMENTE desde
        el context resuelto — elimina la divergencia implicit-vs-explicit entre
        builders. Aditivo: el default_factory existente queda intacto."""
        return cls(
            date=date,
            symbol=context.symbol,
            code_hash=context.code_hash,
            actor_plan_hash=context.actor_plan_hash,
            execution_mode=context.execution_mode,
            engine_order_hash=context.engine_order_hash,
        )
```

Both builders replace their inline `CacheKey(...)` constructions:
- Facade lines 444-450 (which OMIT `engine_order_hash`, relying on default_factory).
- CLI lines 252-259 and 410-417 (which pass it explicitly).
→ all become `CacheKey.from_context(context, day_str)`. Now both pass `engine_order_hash`
explicitly and identically.

**Strictly additive**: the existing `field(default_factory=_engine_order_hash)` default is
NOT removed — pre-C3 test helpers that omit the field keep working. `cache.py` is widely
imported; adding a classmethod has zero blast radius.

### Identical-key confirmation
Because `_engine_order_hash()` is pure/deterministic, `from_context()` produces the SAME
filename the facade got implicitly and the CLI got explicitly. Lock it with a unit test:
- `test_cache_key_from_context.py` (NEW, Fast): assert
  `CacheKey.from_context(ctx, "2026-03-01").file_name() == CacheKey(date=..., engine_order_hash=ctx.engine_order_hash).file_name()`
  AND `== CacheKey(date=..., symbol=ctx.symbol, ... ).file_name()` (implicit-default form),
  proving all three constructions collapse to one filename.

---

## 6. Data flow & integration points

```
operator CLI ─argparse→ main()
   ├─ enumerate_days + chunk_with_warmup            [CORE, PR1]
   ├─ per chunk → _build_chunk_worker (Pool, spawn)
   │     └─ _build_chunk: skip-guard(CacheKey.from_context [PR4]) →
   │           per day: read parquet → replay_one_day() [CORE, PR3]
   │                    → BuildChunkResult counters [PR2 base]
   │                    → storage.save(DayCache(key=CacheKey.from_context...))
   └─ aggregate → exit-code honesty (unchanged)

tests/in-proc → build_nautilus_cache()  (facade adapter)
   ├─ enumerate_days + chunk_with_warmup            [CORE, PR1]
   └─ per day: read parquet → replay_one_day() [CORE, PR3]
              → CacheBuildReport counters [PR2 base]
              → storage.save(DayCache(key=CacheKey.from_context...))  [PR4]
```

**Untouched by necessity**: `multiprocessing.Pool`, `_build_chunk_worker` pickling shim,
Windows spawn-safety, argparse/`--dry-run`/`--allow-partial`/exit codes, the WS-A.1
corruption-aware skip-guard (CLI-only; facade does not gain it in this change),
`build_cache_range_driver.py`'s subprocess contract, `snapshot_copy`, ADR-0008, pickle format.

---

## 7. Sequencing — recommended SAFEST order

**PR4 → PR1 → PR2 → PR3.**

- **PR4 first**: smallest, fully isolated to `cache.py` (additive classmethod) + two call
  sites; zero math/replay risk; gives both builders a single key constructor BEFORE we touch
  their loops, so PR3's snapshot byte-diff isn't confounded by key-construction differences.
- **PR1 second**: pure date math, fast tests, re-exports keep all imports stable.
- **PR2 third**: additive dataclass base + read alias, fast tests.
- **PR3 last**: the only behavior change (clear_data fix); land it on top of an already-
  unified key + math + report so the slow determinism/parity gates attribute any diff solely
  to the replay-loop change. Roll back independently if a gate reddens.

(The proposal noted PR1↔PR4 are swappable; we put PR4 first specifically to de-risk PR3's
byte-diff acceptance.)

---

## 8. ADR-style decisions

| # | Decision | Rationale | Rejected alternative |
|---|----------|-----------|----------------------|
| D1 | New module `cache_build_core.py` under `backend_nautilus/backtest/` | Spawn-safe (qualified import, no `scripts.` dep), keeps heavy engine imports lazy, isolates replay graph from the widely-imported `cache.py` | Extend `cache.py` (over-couples contract layer to pandas/nautilus); put core in `scripts/` (circular-import + pickling hazard) |
| D2 | `CacheKey.from_context()` lives in `cache.py`, additive classmethod | Factory sits next to the type it builds; worker already imports `cache.py`; default_factory preserved so pre-C3 callers unaffected | Remove default_factory (breaks 5+ test helpers); put factory in core (splits CacheKey knowledge across modules) |
| D3 | Keep TWO report types over ONE shared `_BuildCountersBase` | Real semantic difference (`days_attempted` is whole-range only); preserves both import paths + 3-tuple protocol | Single merged dataclass (forces a meaningless `days_attempted` onto chunk scope, breaks chunk semantics) |
| D4 | Canonical counter = `days_skipped_missing_parquet`; CLI gets read-only property alias | Name is spec-mandated in cache-resilience/spec.md and already used by facade; alias shields any out-of-repo log/dashboard consumer | Rename facade to CLI's `_data` name (contradicts the spec); hard rename with no alias (risk to unverifiable external consumers) |
| D5 | `replay_one_day()` standardizes `clear_data()` in `finally` on BOTH paths | Facade's `finally` is the SAFE variant; prevents stale-day contamination after a mid-chunk exception → preserves INVIOLABLE determinism | Standardize on CLI's `try` placement (perpetuates the bug); leave divergent (the duplication this change exists to kill) |
| D6 | Replay seam = function over a DUCK-TYPED engine; pass `trade_ticks_from_df`/`bars_from_df` as params | Nautilus `BacktestEngine` is immutable/unpatchable; a fake-engine seam makes the contamination bug unit-testable in ms; param injection preserves the existing `catalog_helpers` patch points | Monkeypatch nautilus internals (impossible/brittle); only test via the ~1h e2e parity (too slow to capture the bug pre-fix) |
| D7 | Sequence PR4 → PR1 → PR2 → PR3 | Unify key+math+report BEFORE the replay-loop change so PR3's slow byte-diff/determinism gates isolate the single behavior change | PR3 first/early (confounds acceptance, no clean rollback point) |

---

## 9. Two hardest design points (flagged)

1. **Multiprocessing pickling / spawn**: the CORE must be import-clean from a spawned
   Windows worker with NO `scripts.` import and NO non-picklable closures. Mitigated by
   D1 (module-level functions in `backend_nautilus/backtest/`, lazy engine imports). PR3
   must verify `_build_chunk` still pickles cleanly through `Pool.imap_unordered` (the
   `args_tuple` wire format is unchanged; `replay_one_day` is called *inside* the worker,
   never pickled itself).
2. **Immutable Nautilus engine seam**: `BacktestEngine` cannot be monkeypatched internally,
   so the contamination regression (PR3) is provable ONLY via a duck-typed `replay_one_day`
   that accepts a fake engine. The seam's parameter list (engine, snapper, df, the two
   `*_from_df` fns) is the load-bearing design choice that makes the bug testable in
   milliseconds instead of behind the ~1h e2e parity gate.

---

## 10. Risks / unresolved

- **PR3 is the only behavior change** — gate hard (determinism + e2e parity + byte-diff),
  roll back independently.
- **PR2 alias** assumes external consumers only READ the counter; if any out-of-repo tool
  WRITES `days_skipped_missing_data`, the read-only alias won't cover it (unverifiable from
  code — proposal open-question #1; ship a settable alias only if surfaced).
- **Slow gates cadence** (proposal open-question #2): confirm chain-close-only acceptance
  fits delivery; PR1/PR2/PR4 stay on fast unit tests.
- **Facade does NOT gain the WS-A.1 corruption-aware skip-guard** in this change — it stays
  a CLI-only safety. Documented as an accepted, pre-existing asymmetry (out of scope).
```

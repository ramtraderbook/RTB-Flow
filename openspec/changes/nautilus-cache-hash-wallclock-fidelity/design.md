# Design — nautilus-cache-hash-wallclock-fidelity

## Status

Draft (design phase). Reads `proposal.md`. Next phase: tasks.

## Context

RTB-Flow's inviolable invariant is **fidelity**: backtest output must equal live/paper/real
output, bit-exact for the same code + data + config. Two mechanisms protect it, and both have a
gap this change closes:

1. The Nautilus indicator-stream cache invalidates on a `code_hash`. If a file that shapes
   cached/seeded published values is omitted from the hash, the cache serves **stale** values
   after a code change — a lying backtester at screening scale (Tier 1).
2. Time must come from exchange sim-time, never wall-clock, in any path that shapes published
   values. Calculators carry silent `now = arg if arg is not None else wall_clock()` fallbacks
   that are *currently* dead in the actor/cache path but can leak silently if a future code path
   forgets to inject sim-time (Tier 2a).
3. The full-canonical-plan guard is enforced in the two cache builders but not at the shared
   builder seam `build_raw_actors_and_strategy()`, so a non-canonical plan could poison a cache
   artifact under a colliding key (Tier 2b).

Evidence gathered this phase (file:line) is cited inline. The Tier 2a "Open Question" from the
proposal is **resolved with code evidence** below.

## Goals

- G1 (Tier 1): Every file that shapes cached or warmup-seeded published values is an input to
  `code_hash`, so future fixes there invalidate the cache automatically.
- G2 (Tier 2a): Convert silent wall-clock fallbacks in indicator calculators into a **fail-loud**
  structural guarantee, with **zero** `if backtest_mode:` branch in indicator logic.
- G3 (Tier 2b): The shared builder cannot emit a non-canonical actor plan **in a cache-build
  context** under a colliding key.
- G4: No regression to live paper trading (wall-clock is the legitimate live time source) and no
  change to computed cached values. Determinism + fidelity hard gates stay green.

## Non-Goals

- Tier 3 defense-in-depth (`_marker_is_valid()` 3-of-6 fields; data fingerprint in cache key) —
  deferred per proposal.
- `_feed_snapshot` shallow-copy and synthetic-context init — documented, benchmark-gated, not bugs.
- The separate change `nautilus-cache-hash-and-copy-hardening` — distinct, do not merge.

---

## Decisions

### D1 (Tier 1) — Extend the named-file list in `_compute_hash_for_backend_nautilus()`

**Decision.** Append five files to the existing named-file loop in
`backend_nautilus/backtest/cache.py:170-178`, following ADR-4 discipline (add **specific named
files**, never whole dirs):

- `backend_nautilus/indicators/base_accumulator_actor.py` — base class of 15 of 19 actors. It
  sits at the **top level** of `indicators/`, a sibling of the three `rglob`'d subdirs
  (`general`, `orderflow`, `technical`), so it is **never** currently hashed
  (`cache.py:156-164` only walks the three subdirs). It owns warmup resampling
  (`_resample_klines`, `base_accumulator_actor.py:170-212`) and bounded-klines loading
  (`_load_klines_bounded`, `:143-162`) — directly shaping seeded values.
- `backend_nautilus/data/klines.py`, `backend_nautilus/data/klines_1d.py`,
  `backend_nautilus/data/oi_lookup.py` — OHLCV/OI aggregation that **seeds warmup state** for
  VWAP, vwap_multiperiod, volume_profile, price_levels, bar_stats, OI-tracker, OI-signals. The
  actor warmup calls these directly (e.g. `vwap_actor.py:128` → `aggregate_klines_1d`,
  `base_accumulator_actor.py:152` → `load_klines_1m_df`).
- `backend_nautilus/backtest/cache_build_core.py` — owns `chunk_with_warmup()`
  (`:86`, the warmup-window math CLAUDE.md flags *CRÍTICO*) and the canonical-plan guard. Same
  bug family, cheap to add.

**Determinism note.** The hash is order-deterministic by construction: the `rglob` results are
`sorted()` (`cache.py:163`), and the named files are appended in a **fixed source order** inside
the second loop (`cache.py:170-178`). Appending five more named entries in a fixed order keeps the
hash stable across machines and runs. No `set` iteration anywhere in the path.

**Why named files, not whole dirs.** `data/` and `indicators/` (top level) contain volatile or
non-value-shaping files; whole-dir hashing would cause spurious invalidations (ADR-4 rationale
already in the docstring at `cache.py:147-150`).

**Outcome.** This is the only Tier that changes *when* the cache invalidates. It does not change
how any value is computed. The intended consequence is a one-time operator-run rebuild (~26h+),
never part of merge.

---

### D2 (Tier 2a) — REMOVE the wall-clock fallback; calculator raises on absent sim-time

**This resolves the proposal's Open Question.**

#### Evidence — how calculators take time today

The canonical pattern is `now = arg if arg is not None else wall_clock()`. Confirmed at:

- `vwap.py:132-136` (`update_trade`) and `vwap.py:192` (`get_indicators`).
- `vwap_multiperiod.py:322-327` (`update_with_trade`) and `:471` (`get_indicators`).
- `sweep.py:214` (`snapshot_window`) and `:298` (`get_all_indicators`).
- `aggressive.py:254,319,346,401`; `trapped.py:196`; `volume_profile.py:512,931`;
  `footprint.py:111`; `price_levels.py:169,182`.

#### Evidence — the actor ALWAYS injects an explicit timestamp, in BOTH modes

The actor derives time **exclusively** from the Nautilus event clock `tick.ts_event` and passes
it into the calculator. It never calls `datetime.now()`:

- `vwap_actor.py:151` — `sim_ts_ms = tick.ts_event // 1_000_000`, then `:158` injects
  `"timestamp": sim_ts_ms` into the trade dict before `update_trade` (`:161`). The class docstring
  states the wall-clock branches are dead because the actor "Always passes `trade["timestamp"] > 0`"
  (`vwap_actor.py:5-8,93`).
- Same pattern in `sweep_actor.py:170,179,193`, `trapped_actor.py:156-163`,
  `aggressive_actor.py:160,179`, `volume_profile_actor.py:170,182`,
  `vwap_multiperiod_actor.py:214`, `price_levels_actor.py:114`, `footprint_actor.py`.

Crucially, `tick.ts_event` is the **Nautilus event timestamp**: in backtest it is sim-time; in
**live** it is the exchange/event time the TradingNode assigns to the tick — a real, monotonic,
event-driven timestamp, NOT `datetime.now()` read inside indicator logic. The **same actors** run
in live: `run_live_nautilus.py:1442-1453` calls `build_raw_actors_and_strategy(..., live_mode=True,
actor_plan=None)`, instantiating the identical actor classes (`engine_runner.py:814-879`).

**Conclusion:** the wall-clock fallback is **dead in BOTH live and backtest**, because the actor —
the single entry point for both modes — always injects `tick.ts_event`. There is no live path that
relies on the calculator reaching for `datetime.now()` itself.

#### Decision

**Remove the wall-clock fallback branch** from the affected calculator methods. When sim-time is
absent (the argument is `None` *and* no prior `_last_ts_s` exists), the calculator **raises** a
dedicated error (e.g. `MissingSimTimeError(ValueError)`) instead of calling
`datetime.now()`/`time.time()`.

This is the **cleanest** resolution and the one the proposal hoped for: it needs **NO**
`if backtest_mode:` branch in indicator logic, because there is no legitimate caller in either mode
that omits the timestamp. The contract becomes: *the actor always injects exchange-event time; a
calculator that receives no time is a wiring bug and must fail loud.*

Precise fallback semantics to preserve correctness:
- Where a method already prefers `_last_ts_s` before wall-clock (e.g. `vwap.py:192`,
  `vwap_multiperiod.py:324-327`, `:471`), keep the `_last_ts_s` preference; replace ONLY the final
  `else datetime.now()...` with a raise. The first injected tick sets `_last_ts_s`, so steady-state
  is unaffected.
- Where the method takes `now_ts_s`/`now_ts_ms` directly (e.g. `sweep.py:214,298`,
  `aggressive.py:*`, `trapped.py:196`), replace `else time.time()` with a raise on `None`.

#### Why this does NOT violate the `if backtest` anti-pattern

CLAUDE.md forbids `if backtest_mode:` branches *inside indicator logic*; it explicitly permits
branching in time/IO helpers. This decision removes a branch rather than adding one. The
calculator becomes mode-agnostic: it always uses the injected event time and raises on its
absence. There is no mode detection anywhere — the actor seam already unifies both modes, exactly
as `_now_ms()` does in the legacy `backend/` engine.

#### Files to change (Tier 2a)

`indicators/general/vwap.py`, `vwap_multiperiod.py`, `general/volume_profile.py`,
`general/price_levels.py`, `orderflow/sweep.py`, `orderflow/aggressive.py`, `orderflow/trapped.py`,
`orderflow/footprint.py`, `signals/market_mode.py`.

Notes on two non-trivial cases:
- `vwap_multiperiod.py` has additional `datetime.now()` calls in `initialize()`/`update_daily()`
  (`:163,180,210,246,399,420,446`) that are **live-only REST init helpers NEVER called by the
  actor** (`vwap_multiperiod_actor.py:8,20`). These are out of the published-value replay path.
  Decision: **leave them**; narrowing Tier 2a to the actor-driven `update_with_trade`/
  `get_indicators` methods is sufficient and avoids touching live REST rollover logic.
- `market_mode.py` takes `now_ms` with a fallback (allowlisted as "fallback when now_ms is None").
  Apply the same raise-on-None there since the signal path always injects sim-time.

#### Hard gates that must stay green

- `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py`:
  - `test_no_wall_clock_calls_in_backtest_decision_paths_with_allowlist` — AST scanner. Removing
    the fallbacks lets us **shrink the ALLOWLIST** (`:48-60`); each calculator entry whose only
    wall-clock use was the now-removed fallback should be deleted from the allowlist so the scanner
    actively forbids re-introduction. (Keep `report.py`, `nautilus_cache.py` telemetry entries.)
  - `test_wall_clock_monkeypatch_bounded_replay` (`:158`) — already monkeypatches `time.time`,
    `time.monotonic`, and `datetime.now` to raise during a 50k-tick bounded replay and asserts the
    run completes. This proves the fallback is dead today and must keep passing after removal.
- Per-calculator parity tests: `test_vwap_parity.py`, `test_vwap_multiperiod_parity.py`,
  `test_sweep_parity.py`, `test_trapped_parity.py`, `test_aggressive_parity.py`,
  `test_volume_profile_parity.py`, `test_footprint_parity.py`, `test_price_levels_parity.py`.
- Determinism gate (legacy engine guard): `backend/tests/test_backtest_determinism.py`.

A small new unit test per calculator should assert the calculator **raises** when called with no
time and no prior `_last_ts_s` — locking the fail-loud contract.

---

### D3 (Tier 2b) — Cache-context-scoped canonical-plan guard in the shared builder

#### Evidence — the builder has THREE callers with different plans

`build_raw_actors_and_strategy()` (`engine_runner.py:793-906`) is called by:

1. **Cache build (CLI)** — `scripts/build_cache_nautilus.py:284-289`, passes `actor_plan=plan`
   where `plan = full_actor_plan()` and `assert_full_canonical_plan(plan)` is **already** called at
   `:213` before the builder.
2. **Cache build (facade)** — `nautilus_cache.py` builder, `assert_full_canonical_plan(plan)` at
   `:331` before `build_raw_actors_and_strategy`.
3. **Backtest** — `scripts/run_backtest_nautilus.py:1356-1366`, passes
   `actor_plan=plan if dependency_plan_active else None` — i.e. it **legitimately passes a REDUCED
   dependency plan** for screening speed.
4. **Live** — `scripts/run_live_nautilus.py:1442-1453`, passes `actor_plan=None` (full 19) and
   `live_mode=True`.

**Therefore an UNCONDITIONAL `assert_full_canonical_plan()` inside the builder is WRONG** — it
would break legitimate reduced-plan backtests (caller 3) and is irrelevant to live (caller 4).
This is the load-bearing finding: the guard must fire **only in a cache-build context**.

#### Decision

Add an explicit, default-off keyword to the builder and assert only when it is set:

```python
def build_raw_actors_and_strategy(
    ...,
    actor_plan: Any = None,
    execution_mode: str | None = None,
    cache_build: bool = False,   # NEW — only cache builders pass True
) -> tuple[list[Any], Any]:
    ...
    if cache_build:
        from backend_nautilus.backtest.cache_build_core import assert_full_canonical_plan
        assert_full_canonical_plan(actor_plan)   # raises CacheBuildPlanError if reduced/reordered/None
    # ... existing actor construction ...
```

- The two cache builders (callers 1 and 2) pass `cache_build=True`. They already assert before the
  call; the in-builder assert makes the shared seam itself authoritative (belt-and-suspenders,
  defense-in-depth at the exact point a poisoned plan would otherwise flow through).
- Backtest (caller 3) and live (caller 4) pass nothing → `cache_build=False` → no assert → reduced
  plans and live full plans both proceed unchanged.
- `assert_full_canonical_plan` already handles `None` correctly: `getattr(plan, "actors", [])`
  yields `[]`, which `!= FULL_ACTOR_ORDER` → raises. So a cache builder that forgot to pass a plan
  also fails loud. Good.

#### Why a boolean flag, not "detect cache context"

There is **no ambient signal** the builder can read to distinguish "cache build" from "backtest"
— both pass `live_mode=False` and a `BacktestConfig`. The cache-build intent lives only in the
caller. An explicit `cache_build=True` keyword is the honest, minimal, greppable seam. It is a
**caller-supplied flag in a builder (IO/wiring layer)**, not an `if backtest_mode:` branch in
indicator logic — fully within CLAUDE.md's allowed exceptions.

#### Caller audit result

No current caller would be incorrectly broken: only the two cache builders set `cache_build=True`,
and both already pass `full_actor_plan()`. The backtest reduced-plan path and the live full-plan
path are untouched. `cache_verify.py` calls `full_actor_plan()` read-only and does **not** invoke
the builder for writing, so it is unaffected (consistent with the existing comment at
`build_cache_nautilus.py:214-215`).

---

## Risks

- **R1 (Tier 2a, medium) — a hidden caller relies on the fallback.** Mitigation: the existing
  monkeypatch hard-gate (`test_wall_clock_monkeypatch_bounded_replay`) already proves the fallback
  is dead in replay; the AST scanner proves no other backtest-path caller exists; live uses the
  same actors. The new per-calculator raise-on-None unit tests lock it. Residual risk is the
  live-only REST init helpers in `vwap_multiperiod.py` — explicitly left untouched.
- **R2 (Tier 2a, low) — `market_mode.py` signal path.** Verify the signal engine always injects
  `now_ms` before tightening; if any internal call omits it, scope the raise to the published path
  only. Tasks must confirm via `test_signal_parity.py`.
- **R3 (Tier 2b, low) — a future cache builder forgets `cache_build=True`.** Then the in-builder
  assert won't fire, but the **pre-call** `assert_full_canonical_plan` in both existing builders
  still does. The new flag is additive hardening, not the sole guard.
- **R4 (Tier 1, intended) — one-time full cache rebuild.** `code_hash` changes → existing cache
  invalidates. This is the correct outcome; the operator runs the ~26h+ rebuild deliberately, not
  at merge.
- **R5 (fidelity, low) — value drift.** None expected: Tier 1 changes only invalidation timing;
  Tier 2a changes only failure behavior on a dead branch; Tier 2b changes only plan validation in
  cache context. Determinism + parity gates are the backstop.

## Migration / Rollout

1. Land Tier 1 (hash list) + Tier 2b (flag) + Tier 2a (fallback removal + ALLOWLIST shrink) as one
   change; they are independent at runtime but share the fidelity theme.
2. Run the full Nautilus hard-gate suite (`test_no_wall_clock_backtest_paths.py`, parity tests,
   `test_run_fidelity_gates.py`) + `backend/tests/test_backtest_determinism.py`.
3. Do NOT trigger a cache rebuild as part of merge. The operator rebuilds when he next runs
   backtesting, per CLAUDE.md cache lifecycle.

## Open Questions (resolved)

- **Tier 2a context detection** — RESOLVED: no context detection needed. The actor seam injects
  `tick.ts_event` in both modes, so the fallback is removed outright and the calculator fails loud
  on absent time. Zero `if backtest` branch.

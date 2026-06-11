# Proposal: nautilus-generator-integration (WU 3.6)

> Phase: propose · Project: rtb-flow-v1.0 · Store: hybrid
> Engram: `sdd/nautilus-generator-integration/proposal`
> Reads: `sdd/nautilus-generator-integration/explore` · Builds on: SDD-2 (mass-batch evaluator)
> Date: 2026-06-10

## Executive Summary

Make the Strategy Generator's **Auto** and **Manual** modes evaluate strategies through the
**Nautilus** engine (reusing SDD-2's `batch_evaluate_from_nautilus_cache`) behind a `use_nautilus`
flag, while keeping the **legacy** engine intact and **default**. Evaluation runs in a new
**subprocess worker** under `.venv-nautilus` because the FastAPI main process (default venv) cannot
import `backend_nautilus`. **LLM mode is deferred** (iterative LLM-feedback loop, incompatible with
batch-first). Results are always `result_class="SCREENING"`; finalists must be re-run as fresh
Nautilus replay to be promotable.

## Intent

### Problem / why now
The legacy Generator backtests strategies **sequentially, one at a time** via `BacktestReplay`. The
canonical engine going forward is Nautilus (`backend_nautilus/`), and SDD-2 already delivered a
mass-batch evaluator (`batch_evaluate_from_nautilus_cache`) that loads the day cache once and fans
out to N isolated contexts. The Generator — the highest-volume consumer of backtests (hundreds to
thousands of candidates per run) — still runs on the legacy path. Wiring Auto + Manual generation to
the Nautilus batch evaluator unlocks amortized, higher-fidelity screening on the canonical engine
without touching the legacy engine that still powers the supervisor, AI Engine, and LLM Generator.

### Success looks like
- An operator flips a "Nautilus engine" toggle in the Generator UI; Auto/Manual runs evaluate via the
  Nautilus batch worker and produce ranked `FitnessResult` rows identical in shape to the legacy path.
- Results are clearly marked **SCREENING**, so the operator knows finalists need a fresh replay before
  promotion.
- Default behavior (`use_nautilus=false`) is byte-for-byte the current legacy experience.

## Scope (in-scope)

1. **NEW `backend_nautilus/generator/nautilus_batch_worker.py`** (~150 lines). A subprocess invoked
   via the `.venv-nautilus` python (path resolved from `NAUTILUS_VENV_PATH` env/config, **never
   hardcoded**). It:
   - reads the run config from the DB by `run_id`;
   - writes all generated strategy dicts to a shared tmpdir as **named YAML files**;
   - calls `batch_evaluate_from_nautilus_cache` once (single amortized cache load);
   - adapts the metric key `avg_duration` → `avg_duration_seconds` (and any other gaps) so the
     FitnessEvaluator ranks correctly;
   - runs `FitnessEvaluator.evaluate()` per result;
   - writes `FitnessResult` rows to the DB using the existing schema, tagged `result_class="SCREENING"`.
2. **MOD `backend/api/generator_routes.py`**: add `use_nautilus: bool = False` to the Auto (`/run`)
   and Manual (`/run-manual`) request bodies; when true, dispatch to the Nautilus batch worker
   subprocess instead of the legacy in-process / `worker_manual.py` path.
3. **MOD frontend Generator config**: a Nautilus engine toggle plus a "requires pre-built Nautilus
   cache" note and a visible SCREENING indicator on results.
4. **DB**: additive `result_class` column migration (default SCREENING for the Nautilus path) if the
   generator results table lacks it.

## Non-goals (out of scope)

- **LLM mode** — deferred. `StrategyIterator` needs each iteration's metrics to prompt the next, which
  is incompatible with pre-generate-all-then-batch. Separate future slice; LLM stays on legacy.
- **Replacing/removing the legacy engine** — it stays and remains the default.
- **Live/paper UI control or testnet-in-UI** — separate follow-ups.
- **Nautilus cache auto-build** — pre-building the Nautilus-native cache is an **operator
  prerequisite** for this slice. Surface the dependency and fail clearly when missing; do not build it
  here.
- **Changing the batch evaluator's SCREENING / compat contract** — reused as-is.
- **Changing any signal/indicator logic.**

## Approach (Option C — the only viable path) + rationale

The venv constraint is **physical**: the main FastAPI process runs under the default venv and cannot
import `backend_nautilus` (which needs `.venv-nautilus`). In-place swaps (Approach A) and a parallel
`NautilusGeneratorEngine` (Approach B) both die on this. **Option C — dual-path flag + Nautilus
subprocess worker** is the only viable design and reuses the existing manual/LLM worker precedent:

- The route handler stages the run config (and generated strategy dicts) where the worker can read
  them (DB + shared tmpdir), then spawns the worker via the configured `.venv-nautilus` python.
- The worker does all `backend_nautilus` work in isolation, leveraging the batch evaluator's
  single-load amortization, and writes results back through the existing DB schema.
- Legacy path is untouched and remains the default, so zero regression risk to supervisor/AI/LLM.

## Fidelity guardrails (INVIOLABLE)

- **Always SCREENING.** Generator-via-Nautilus results are always `result_class="SCREENING"`
  (cache-backed, `compat_fixed_slippage`). Finalists MUST be re-run as fresh Nautilus replay
  (`run_backtest_nautilus.py`) to be promotable. The UI must communicate this.
- **No silent fallback.** If the Nautilus-native cache is MISSING for the requested range, the worker
  **FAILS with a CLEAR error surfaced to the UI**. It must NEVER silently fall back to the legacy
  engine — that would violate the SCREENING contract and mislead the operator.
- **Legacy untouched + default.** `use_nautilus=false` is byte-for-byte the current behavior; the
  legacy `backend/` engine (supervisor / AI / LLM) keeps working unchanged.
- **No signal/indicator logic changes.**

## Acceptance criteria

1. With `use_nautilus=true`, an Auto or Manual generator run dispatches to the Nautilus subprocess
   worker, which evaluates the generated strategies via `batch_evaluate_from_nautilus_cache` and
   writes `FitnessResult` rows (ranked the same way the legacy path ranks them).
2. The worker runs under `.venv-nautilus` (path from config/env, not hardcoded); the main process
   never imports `backend_nautilus`.
3. Results carry `result_class="SCREENING"`; the UI shows it; no path emits a non-SCREENING class from
   the cache.
4. Missing Nautilus cache → clear error surfaced to the UI; NO silent legacy fallback.
5. `use_nautilus=false` (default) → legacy path byte-for-byte unchanged; LLM mode unchanged.
6. The `avg_duration`→`avg_duration_seconds` adapter (and any other metric-key gaps) is handled so
   FitnessEvaluator ranks correctly.
7. Tests: worker unit/integration test (under `.venv-nautilus` on a tiny cache fixture or mocked
   evaluator); generator_routes dispatch test (legacy vs nautilus); no regression to the legacy
   generator tests (root `tests/`).

## Risks / open questions

1. **venv path discovery** — `NAUTILUS_VENV_PATH` from env/config, never hardcoded; validate existence
   and emit a clear error if misconfigured.
2. **Nautilus cache pre-build UX dependency** — a NEW operator prerequisite (separate format/script
   from the legacy cache). Missing-cache must produce a clear UI error, never a silent fallback.
3. **Scale** — the batch evaluator is single-process; 1000+ strategies may need chunking / a worker
   pool. Benchmark first; chunking is a possible follow-up, not in this slice.
4. **DB additive migration** — `result_class` column must be additive and backward-compatible with
   existing rows.
5. **Metric-key parity** — `avg_duration`→`avg_duration_seconds` and any other gaps (e.g.
   `by_exit_reason` missing → minor UI breakdown loss, not a blocker) must be adapted so ranking is
   correct.
6. **Not breaking legacy** — dispatch must be a clean fork; legacy default path and LLM mode must stay
   identical.

## Constraints

Fidelity inviolable (SCREENING, no silent fallback). Legacy untouched + default. Secrets/paths from
config. strict_tdd; `backend_nautilus` tests use `.venv-nautilus` (3.14); legacy generator tests in
root `tests/`. Review budget ~400 lines, single PR. delivery_strategy=ask-on-risk,
chain_strategy=stacked-to-main.

## Next

`sdd-spec` and `sdd-design` (parallel). Suggested capability: `nautilus-generator-screening`.

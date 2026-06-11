# Proposal: Nautilus Generator LLM Dispatch

## Intent

LLM mode is the last Generator mode still 100% legacy — Manual and Auto already screen on the
canonical Nautilus engine (WU 3.6, PRs #11–#13). LLM mode's value is its **per-iteration feedback
loop**: Strategy N+1 is designed from Strategy N's backtest metrics. Routing each iteration's
evaluation through Nautilus closes the migration while preserving that loop exactly. The loop is
non-negotiable — it IS the mode.

## Scope

### In Scope
- `use_nautilus: bool = False` on `LLMRunBody`; venv guard before DB write (missing → HTTP 400, no run state, no fallback).
- Thread the flag: route → `config_json` → `worker.py` → `engine.run_llm` → `StrategyIterator`.
- New per-iteration Nautilus eval coroutine (batch-of-1 micro-run) + `FitnessResult → IterationResult` adapter in `iterator.py`.
- Micro-run row cleanup (DELETE after result read).
- New test file `tests/test_llm_nautilus_dispatch.py`.

### Out of Scope (non-goals)
- NO change to `nautilus_batch_worker.py` (reused as-is).
- NO long-lived IPC worker (Option B rejected).
- NO round-based batching (Option C rejected — breaks per-strategy feedback).
- NO change to legacy `use_nautilus=false` LLM path (byte-for-byte unchanged).
- LLM prompt / catalog / validation logic untouched.

## Capabilities

### New Capabilities
- None.

### Modified Capabilities
- `nautilus-generator-screening`: extend dispatch contract to LLM mode (`POST /api/generator/llm/runs`). Per iteration, when `use_nautilus=true`, stage 1 strategy as a temp micro-run, spawn the unchanged Nautilus worker, read the `FitnessResult`, adapt to `IterationResult`, feed the next iteration.

## Approach

**Option A — per-iteration batch-of-1 micro-run** (recommended in exploration). Each LLM iteration:
stage one strategy as an ephemeral `generator_runs` row → spawn `nautilus_batch_worker` via
`NAUTILUS_VENV_PATH` (read from `backend.config`) → `asyncio.wait_for(to_thread(proc.wait), timeout)`
→ read `FitnessResult` from DB → adapt to `IterationResult` → DELETE micro-run row → feed PromptBuilder
unchanged. Reuses the proven Manual/Auto launch pattern; zero new Nautilus code. ~240 lines, single PR.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend/api/generator_routes.py` | Modified | `use_nautilus` on `LLMRunBody`, venv guard, thread into config_json |
| `backend/generator/worker.py` | Modified | Extract `use_nautilus` from config_json → engine |
| `backend/generator/engine.py` | Modified | Pass `use_nautilus` to `StrategyIterator` |
| `backend/generator/llm_designer/iterator.py` | Modified | Eval coroutine + adapter + wiring |
| `backend_nautilus/generator/nautilus_batch_worker.py` | Unchanged | Reused as-is |
| `tests/test_llm_nautilus_dispatch.py` | New | Flag threading, adapter, mock subprocess |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| `sortino_ratio` absent in `FitnessResult` | High | Adapter passes 0.0; PromptBuilder reads via `.get()` — safe, no regression |
| Subprocess-within-subprocess on Windows (grandchild) | Med | Fresh log file per Nautilus run; verify log handle inheritance |
| Micro-run rows accumulate (1 per iteration) | Med | DELETE row immediately after result read |
| Stop-signal latency during `proc.wait` | Med | Add timeout to wait + poll `stop_requested` between cycles |
| Missing cache breaks run | Med | Hard error `NAUTILUS_CACHE_MISSING` (no fallback); UI must communicate |

## Rollback Plan

Revert the single PR. The flag defaults to `False`, so legacy LLM path is the fallthrough; no schema
migration, no data changes beyond ephemeral micro-run rows (already DELETEd). Reverting restores the
exact prior LLM behavior.

## Dependencies

- `NAUTILUS_VENV_PATH` configured and `.venv-nautilus` present (same gate as Manual/Auto).
- Pre-built indicator cache covering the run window (same gate as Manual mode).

## Success Criteria

- [ ] LLM run with `use_nautilus=true` completes N iterations, each evaluated by the Nautilus worker, results tagged `SCREENING`.
- [ ] Feedback loop intact: metrics from iteration N visible in iteration N+1's prompt.
- [ ] Legacy `use_nautilus=false` LLM path unchanged (byte-for-byte).
- [ ] Missing venv → HTTP 400 before any DB write or Popen.
- [ ] Main FastAPI process never imports `backend_nautilus`.
- [ ] Single PR, ~240 lines, within the ~400-line budget.

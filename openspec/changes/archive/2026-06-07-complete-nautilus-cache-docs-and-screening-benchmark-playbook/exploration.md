# Exploration: Complete Nautilus Cache Docs and Screening Benchmark Playbook

**Change ID:** `complete-nautilus-cache-docs-and-screening-benchmark-playbook`  
**Phase:** SDD explore  
**Date:** 2026-06-06  
**Scope guard:** Exploration only. No implementation, no builds, no trading math/fill/order changes.

---

## Executive Summary

Slices A and B materially changed the operator contract for Nautilus cache usage:

- Slice A made Nautilus-native cache strict, physically distinct, and SCREENING-only.
- Slice B exposed explicit API/UI `cache_mode`: `none | nautilus_native | legacy`.
- Fresh Nautilus replay remains the validation path; cache results must never be treated as final edge proof.

The code and OpenSpec cache contract are ahead of several docs. The highest-risk stale docs are the ones an operator would read before running benchmarks: `docs/NAUTILUS_BACKTESTER_USAGE.md`, `docs/NAUTILUS_COMPLETION_PLAN.md`, `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`, `docs/MIGRACION_NAUTILUS.md`, and possibly the cache sections in `CLAUDE.md` / `docs/INDICATOR_CACHE.md`.

Recommended next scope: **docs-only** update that aligns CLI/API/UI cache semantics, adds a benchmark playbook with expected outputs, and explicitly repeats the rule: **Nautilus cache = SCREENING; final validation = fresh Nautilus replay.** No lightweight helper script is needed for this slice.

---

## Artifacts Read

| Area | Files |
|---|---|
| Project guardrails | `CLAUDE.md` |
| Current Nautilus docs | `docs/NAUTILUS_BACKTESTER_USAGE.md`, `docs/NAUTILUS_COMPLETION_PLAN.md`, `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`, `docs/MIGRACION_NAUTILUS.md` |
| Cache docs/specs | `docs/INDICATOR_CACHE.md`, `openspec/specs/indicator-cache/spec.md`, `openspec/specs/nautilus-cache-contract/spec.md` |
| Fidelity/execution specs | `openspec/specs/fidelity/spec.md`, `openspec/specs/execution/spec.md` |
| Slice A/B evidence | archived `complete-nautilus-cache-consolidation-and-screening-benchmarks`, archived `complete-nautilus-api-ui-cache-mode-clarity` |
| Current implementation references | `scripts/run_backtest_nautilus.py`, `scripts/build_cache_nautilus.py`, `backend_nautilus/backtest/cache.py`, `backend_nautilus/backtest/nautilus_cache_evaluator.py`, `backend_nautilus/backtest/legacy_cache_bridge.py`, `backend_nautilus/api/backtest_routes.py`, `frontend/src/components/nautilus/NautilusPanel.jsx` |
| Current tests | `backend_nautilus/tests/test_cache_contract.py`, `backend_nautilus/tests/test_cache_parity.py`, `backend_nautilus/tests/test_api_backtest.py` |

---

## 1. Current Documentation State

### `docs/NAUTILUS_BACKTESTER_USAGE.md`

Good/current:

- Documents result classes: `VALIDATED`, `SCREENING`, `EXPERIMENTAL`, `BLOCKED`.
- States any cache path is `SCREENING` and candidates require fresh Nautilus replay.
- Documents cache sources: `none`, `nautilus_native`, `legacy_indicator_bridge`.
- Includes benchmark commands for fidelity gates, bounded compat fresh replay, bounded native fresh replay, and Nautilus cache build.
- Troubleshooting mentions canonical `backend_nautilus/backtest/cache.py`, strict key fields, stale detection, and heavy cache parity expectations.

Gaps/stale pieces:

- CLI arguments table does not yet clearly include the newer operational flags: `--execution-mode`, `--planner-mode`, `--max-ticks`, `--use-nautilus-cache`, `--cache-dir`, `--use-indicator-cache`, `--force-native`, `--parity-report`.
- Benchmark section has a cache build command but no matching `--use-nautilus-cache` evaluation command with expected `SCREENING`, `cache_source=nautilus_native`, and `cache_stats` output.
- API/UI section still describes the old flow and does not document request body `cache_mode` / `cache_dir`, deprecation of `use_indicator_cache`, or UI cache selector labels.
- Tests section says 11 API smoke tests; current API suite is 44/44 after Slice B.

### `docs/NAUTILUS_COMPLETION_PLAN.md`

Good/current:

- Correctly keeps migration incomplete until paper/live same path and planner parity are solved.
- States cache is screening only.
- States fidelity gates and result classification exist.

Gaps/stale pieces:

- Cache consolidation status should reflect Slice A/B: strict native cache contract and API/UI explicit cache mode are done, while Nautilus-native mass batch/generator integration remains pending.
- It may still imply “two cache paths coexist” without distinguishing active strict native path from retained legacy bridge/deprecated compatibility files.
- Needs an operator-facing statement that docs/API/UI now use `cache_mode`, not a generic cache checkbox.

### `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`

Good/current:

- Strong two-lane architecture: Lane A SCREENING cache, Lane B fresh validation.
- Acceptance gates include cache-vs-fresh parity and performance benchmark reporting.
- Explicit non-goal: trust cache as final edge proof.

Gaps/stale pieces:

- Phase 3 says cache consolidation is partial with two cache paths coexisting. After Slice A/B, this should be refined: strict cache contract + explicit API/UI are complete; true batch screening / Generator integration / performance targets remain open.
- Work-unit table should mark completed sub-items or split “Cache consolidation” into completed contract/API clarity vs pending batch/perf work.
- Pointers should mention `cache_mode` and the benchmark playbook section once added.

### `docs/MIGRACION_NAUTILUS.md`

High stale risk:

- Still says “Sin indicator cache” for Nautilus and that mass batch evaluation should use the old backend.
- Still presents frontend/API status from an older migration point in some sections.
- Should either be updated minimally with a “current status superseded by…” note or have the Nautilus cache/backtester sections corrected.

### `CLAUDE.md`

Mostly current for guardrails, but cache sections are legacy-oriented:

- The “Indicator Stream Cache” section describes legacy `scripts/build_cache_incremental.py` and Generator auto-detect only.
- Nautilus commands do not mention `--use-nautilus-cache`, `--cache-dir`, `cache_mode`, or SCREENING benchmark workflow.

Recommended: small update only if needed to avoid agent/operator confusion. Do not duplicate full playbook; point to `docs/NAUTILUS_BACKTESTER_USAGE.md`.

### `docs/INDICATOR_CACHE.md`

This is legacy cache documentation and should remain mostly legacy. Add a short warning/banner if touched:

- This doc describes legacy `backend/` indicator cache / Generator cache.
- Nautilus-native cache lives at `data/nautilus_indicator_cache/btcusdt_precise` and is documented in `docs/NAUTILUS_BACKTESTER_USAGE.md`.

---

## 2. Gaps Created by Explicit `cache_mode` and Strict Native Cache Contract

| Gap | Why it matters |
|---|---|
| Docs still emphasize boolean/generic “indicator cache” in places | Operators may choose legacy bridge believing it is Nautilus-native. |
| API docs lack `cache_mode` contract | API clients may keep using deprecated `use_indicator_cache` and accidentally invoke legacy bridge. |
| UI docs lack selector semantics | UI now has three options; docs should explain trust level and incompatible combinations. |
| Benchmark docs lack native cache eval command | Operators can build cache but not know the exact eval command or expected metadata. |
| Roadmap docs understate completed Slice A/B work | Maintainers may re-plan already-completed cache contract/API tasks. |
| Migration docs still say Nautilus has no indicator cache | False negative: discourages correct screening path and pushes users back to legacy. |
| Legacy vs native cache directories not repeated everywhere | `data/indicator_cache/...` vs `data/nautilus_indicator_cache/...` confusion can cause stale/wrong-path runs. |
| Strict hard-fail behavior not prominent enough | Operators may expect missing/stale native cache to fallback; current native cache should fail clearly. |

---

## 3. Recommended Documentation Update Locations

### Primary files

1. **`docs/NAUTILUS_BACKTESTER_USAGE.md`** — main operator playbook.
   - Update CLI flags table.
   - Add “Cache modes” section: CLI flags + API `cache_mode` + UI selector mapping.
   - Add native cache build/eval workflow with expected metadata.
   - Add benchmark matrix and expected outputs.
   - Update API request example and API tests count.

2. **`docs/NAUTILUS_COMPLETION_PLAN.md`** — migration truth/status.
   - Update cache row/status to reflect strict native cache + explicit API/UI done.
   - Keep migration incomplete due to paper/live same-path, planner parity, L2/depth, mass batch targets.

3. **`docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`** — roadmap status.
   - Refine Phase 3 into completed vs pending parts.
   - Keep two-lane SCREENING/VALIDATION invariant.
   - Point to benchmark playbook.

### Secondary / optional files

4. **`docs/MIGRACION_NAUTILUS.md`** — fix stale “no Nautilus cache” statements or add a supersession note.
5. **`CLAUDE.md`** — small pointer under Nautilus/backtest/cache commands if needed.
6. **`docs/INDICATOR_CACHE.md`** — optional banner: legacy cache doc; Nautilus cache documented elsewhere.
7. **OpenSpec canonical specs** — no required change for docs-only. If the proposal wants durable API/UI cache-mode requirements outside archived Slice B, create/sync a canonical spec from `openspec/changes/archive/2026-06-07-complete-nautilus-api-ui-cache-mode-clarity/specs/nautilus-api-ui-cache-mode/spec.md` or add an operator-doc requirement to a docs-focused spec.

---

## 4. Benchmark Playbook Candidates

Use the Nautilus venv explicitly in all commands:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe
```

### A. Fidelity gates

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_fidelity_gates.py
```

Expected:

- Exit 0.
- `fidelity_gates_summary.json` written.
- `GATE_PASS all`.
- `nautilus_trader_available=true`.

### B. Native cache build dry-run

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/build_cache_nautilus.py \
  --from 2026-03-10 --to 2026-03-12 \
  --chunk-days 3 --warmup-days 0 \
  --dry-run
```

Expected:

- Shows cache path `data/nautilus_indicator_cache/btcusdt_precise`.
- Shows validation key with `symbol`, `execution_mode`, `code_hash`, `actor_plan_hash`.
- No cache files created.

### C. Native cache build for screening

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/build_cache_nautilus.py \
  --from 2026-03-10 --to 2026-03-12 \
  --chunk-days 3 --warmup-days 0
```

Expected:

- Cache artifacts under `data/nautilus_indicator_cache/btcusdt_precise`.
- Output prints validation key.
- Built cache remains `compat_fixed_slippage` / full canonical actor plan.

### D. Native cache eval (SCREENING)

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-12 \
  --execution-mode compat_fixed_slippage \
  --use-nautilus-cache
```

Expected:

- Exit 0 only if all requested cache days are present and valid.
- `metrics.json`: `result_class=SCREENING`, `cache_source=nautilus_native`.
- `cache_stats`: requested/validated dates, cache dir, code hash, actor plan hash, execution mode, `validation_status=valid`, `result_usage=SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED`.
- Any stale/missing cache should hard-fail, not silently fallback.

### E. Legacy bridge eval (SCREENING, deprecated bridge)

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-12 \
  --use-indicator-cache
```

Expected:

- Uses `data/indicator_cache/btcusdt_precise`.
- `metrics.json`: `result_class=SCREENING`, `cache_source=legacy_indicator_bridge`.
- Docs should warn this bridge is deprecated/lenient and not native cache validation.

### F. Fresh compat replay (VALIDATED baseline)

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-10 \
  --execution-mode compat_fixed_slippage \
  --max-ticks 10000
```

Expected:

- `result_class=VALIDATED`.
- `cache_source=none` or null in API response.
- Compatibility baseline only; not final native paper/live proof.

### G. Fresh native replay (VALIDATED/EXPERIMENTAL depending gates)

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-10 \
  --execution-mode nautilus_trade_fill \
  --force-native \
  --max-ticks 10000 \
  --parity-report
```

Expected:

- No cache flags.
- `cache_source=none`.
- `native_fills_count >= 1` when trades occur.
- `result_class=VALIDATED` if gates passed, otherwise `EXPERIMENTAL` for untested gates; failed gates should block.

### H. Determinism / parity gates

Document as separate from quick benchmarks:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_cache_contract.py \
  backend_nautilus/tests/test_cache_parity.py::test_cache_roundtrip_preserves_snapshots_with_strict_tolerance \
  backend_nautilus/tests/test_cache_parity.py::test_cache_reader_matches_fresh_snapshot_replay_at_1e10 \
  backend_nautilus/tests/test_determinism_nautilus_fill.py \
  -q --tb=short
```

Long/on-demand gate:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_backtest_determinism.py -q --tb=short
```

Expected note: this can take ~12–13 minutes based on prior context (`8 passed in 758.85s`). Do not put it in the quick benchmark loop.

---

## 5. Docs-Only vs Lightweight Helper

Recommendation: **docs-only**.

Why:

- Existing scripts already cover all required actions: fidelity gates, cache build, cache eval, fresh compat replay, fresh native replay.
- Slice A/B already added automated tests for cache contract and API mode mapping.
- A helper script would add code review/test burden without closing a clear operator gap.
- The main problem is stale/ambiguous documentation, not missing executable capability.

Possible future helper, out of scope: `scripts/benchmark_nautilus_screening.py` that runs a fixed sequence and writes a JSON report. Only add later if operators repeatedly run the playbook incorrectly.

---

## 6. Risks of Stale / Incorrect Docs

| Risk | Severity | Notes |
|---|---:|---|
| Cache result treated as final edge proof | High | Directly violates fidelity and can lead to real-money false confidence. |
| Operator uses legacy bridge while believing it is Nautilus-native | High | `legacy_indicator_bridge` is SCREENING and lenient; docs must name it. |
| Stale docs say Nautilus has no cache | Medium | Pushes users back to legacy workflows and hides Slice A/B work. |
| Missing/stale native cache expected to fallback | Medium | Current strict native contract should hard-fail; fallback expectation causes confusion. |
| Benchmark numbers compared across different modes | Medium | `none`, `nautilus_native`, `legacy` and `nautilus_trade_fill` have different trust semantics. |
| API clients keep using `use_indicator_cache` | Medium | Deprecated field maps to legacy, not native. |
| Roadmap re-plans completed work | Low/Medium | Wastes SDD cycles and increases chance of conflicting changes. |

---

## 7. Recommended Scope for Next Proposal

### In scope

- Update `docs/NAUTILUS_BACKTESTER_USAGE.md` with:
  - complete CLI flag table;
  - cache mode semantics for CLI/API/UI;
  - request/response examples;
  - benchmark playbook;
  - expected `metrics.json` / API metadata;
  - updated tests count and long-gate notes.
- Update `docs/NAUTILUS_COMPLETION_PLAN.md` and `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` status matrices.
- Minimal stale-note fixes in `docs/MIGRACION_NAUTILUS.md` and/or `CLAUDE.md` if needed.
- Optional short banner in `docs/INDICATOR_CACHE.md` clarifying legacy vs Nautilus cache docs.
- No tests required for docs-only beyond doc review; do not run builds.

### Out of scope

- Any change to indicator math, strategy evaluation, order/fill semantics, native execution, paper/live, L2/depth, or legacy `backend/` trading code.
- New benchmark runner script.
- Generator integration with Nautilus-native cache.
- Making cache results `VALIDATED`.
- Removing legacy bridge or compatibility cache files.
- Frontend build or UI implementation changes.

### Likely files

| File | Expected change size | Notes |
|---|---:|---|
| `docs/NAUTILUS_BACKTESTER_USAGE.md` | 120–220 lines | Primary playbook update. |
| `docs/NAUTILUS_COMPLETION_PLAN.md` | 20–50 lines | Status refresh. |
| `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` | 30–70 lines | Phase 3 split/status refresh. |
| `docs/MIGRACION_NAUTILUS.md` | 10–40 lines | Stale Nautilus cache/frontend notes. |
| `CLAUDE.md` | 5–20 lines | Optional pointer only. |
| `docs/INDICATOR_CACHE.md` | 5–15 lines | Optional legacy banner. |

Review workload forecast: **~190–415 changed lines**, depending how much duplication is avoided. Keep under 400 by making `docs/NAUTILUS_BACKTESTER_USAGE.md` the single detailed playbook and using pointers elsewhere.

---

## 8. Open Questions for Proposal

1. Should `docs/MIGRACION_NAUTILUS.md` be fully refreshed or marked as historical with pointers to newer Nautilus docs?
2. Should the archived Slice B API/UI cache-mode spec be promoted to a canonical OpenSpec domain spec?
3. Should `CLAUDE.md` include a short Nautilus-native cache command, or only link to the usage guide to avoid drift?
4. Should benchmark playbook include elapsed-time targets now, or only command/output metadata until stable local measurements are collected?

---

## Result Contract

```yaml
status: completed
executive_summary: >
  Exploration found that code/OpenSpec now define strict Nautilus-native cache and explicit API/UI cache_mode, but several operator docs still describe older cache/frontend states. Recommend a docs-only SDD slice centered on NAUTILUS_BACKTESTER_USAGE.md plus status refreshes in completion/roadmap docs, with a benchmark playbook that clearly separates SCREENING cache runs from VALIDATED fresh replay.
artifacts:
  written:
    - openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/exploration.md
  read:
    - CLAUDE.md
    - docs/NAUTILUS_BACKTESTER_USAGE.md
    - docs/NAUTILUS_COMPLETION_PLAN.md
    - docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md
    - docs/MIGRACION_NAUTILUS.md
    - docs/INDICATOR_CACHE.md
    - openspec/specs/indicator-cache/spec.md
    - openspec/specs/nautilus-cache-contract/spec.md
    - openspec/specs/fidelity/spec.md
    - openspec/specs/execution/spec.md
    - archived Slice A/B OpenSpec artifacts
    - scripts/run_backtest_nautilus.py
    - scripts/build_cache_nautilus.py
    - backend_nautilus/api/backtest_routes.py
    - frontend/src/components/nautilus/NautilusPanel.jsx
next_recommended: >
  Proceed to proposal for a docs-only change. Offer one proposal question round focused on documentation scope, whether MIGRACION_NAUTILUS should be historical vs refreshed, and whether API/UI cache-mode spec should be promoted to canonical OpenSpec.
risks:
  - Stale docs can cause cache SCREENING output to be mistaken for validation-grade edge.
  - Legacy bridge can be confused with Nautilus-native cache if docs do not use cache_mode names consistently.
  - Roadmap/completion docs may re-plan completed Slice A/B work unless status is refreshed.
  - Review size can exceed 400 lines if multiple docs duplicate the full benchmark playbook.
skill_resolution: paths-injected (empty set)
memory_persistence: unavailable - no callable Engram memory tools were present; OpenSpec artifact is the durable record.
```

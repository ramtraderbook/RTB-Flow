# Tasks: Complete Nautilus Professional Backtester Foundation

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 370–650 |
| 400-line budget risk | Medium-high |
| Chained PRs recommended | Maybe — split if code/tests exceed 400 before docs |
| Suggested split | Slice A: code+tests; Slice B: docs/UI polish if needed |
| Delivery strategy | ask-on-risk |
| Chain strategy | auto-forecast |

Decision before apply: If implementation forecast exceeds 400 changed lines after code/tests, pause and split docs into a follow-up commit/PR slice.

---

## Phase 1: Fidelity Gate Summary Metadata

- [x] 1.1 In `scripts/run_fidelity_gates.py`, add `_environment_metadata() -> dict` returning `python_executable`, `python_version`, `nautilus_trader_available`, optional `nautilus_trader_version`, `generated_at_utc`, and `cwd`.
- [x] 1.2 In `scripts/run_fidelity_gates.py`, merge `_environment_metadata()` into the top-level summary written to `fidelity_gates_summary.json`.
- [x] 1.3 Preserve existing summary fields: `gate_status`, `failed_gates`, `untested_gates`, `command`, and `returncode`.
- [x] 1.4 Add/extend tests in `backend_nautilus/tests/test_run_fidelity_gates.py` proving summary metadata exists and `_gate_result()` behavior remains unchanged.

## Phase 2: Robust Gate Status Resolution

- [x] 2.1 In `scripts/run_backtest_nautilus.py`, update `get_gate_status()` so missing summary still returns `untested` with expected gates.
- [x] 2.2 Update `get_gate_status()` so invalid JSON returns `untested` with an error field.
- [x] 2.3 Update `get_gate_status()` so summaries with no `nautilus_trader_available` field return `untested` with warning `summary_missing_environment_metadata`.
- [x] 2.4 Update `get_gate_status()` so summaries with `nautilus_trader_available=false` return `untested` with warning `summary_generated_without_nautilus_trader` and do not preserve failed gates as blockers.
- [x] 2.5 Preserve valid failed gate behavior: summaries with `nautilus_trader_available=true` and failed gates return `failed` with failed gate names.
- [x] 2.6 Preserve valid passed gate behavior: summaries with `nautilus_trader_available=true` and no failed gates return `passed`.
- [x] 2.7 Add/extend tests in `backend_nautilus/tests/test_run_backtest_nautilus.py` for missing, invalid, legacy, wrong-env, valid failed, and valid passed summaries.

## Phase 3: Result Classification Metadata

- [x] 3.1 In `scripts/run_backtest_nautilus.py`, add result class constants: `VALIDATED`, `SCREENING`, `EXPERIMENTAL`, `BLOCKED`.
- [x] 3.2 Add `_classify_result(execution_mode, used_cache, gate_status) -> str` with rules from design.
- [x] 3.3 Add `_annotate_result_class(metrics, execution_mode, used_cache, cache_source, gate_status) -> None` to write `result_class`, `gate_status`, `gate_metadata`, and `cache_source`.
- [x] 3.4 Call `_annotate_result_class()` in the Nautilus-native cache branch with `used_cache=True`, `cache_source="nautilus_native"`.
- [x] 3.5 Call `_annotate_result_class()` in the legacy indicator cache branch with `used_cache=True`, `cache_source="legacy_indicator_bridge"`.
- [x] 3.6 Call `_annotate_result_class()` in the fresh replay branch with `used_cache=False`, `cache_source="none"`.
- [x] 3.7 Ensure no unsupported mode silently writes successful metrics; `nautilus_l2_fill` remains explicit hard-fail.
- [x] 3.8 Add tests for classification helper behavior: cache -> `SCREENING`, fresh native passed -> `VALIDATED`, fresh native untested -> `EXPERIMENTAL`, fresh compat -> `VALIDATED`.

## Phase 4: API Metadata Passthrough

- [x] 4.1 In `backend_nautilus/api/backtest_routes.py::get_run_result()`, pass through `result_class` from `metrics.json` to the top-level response.
- [x] 4.2 Pass through `gate_status`, `gate_metadata`, and `cache_source` from `metrics.json` to the top-level response.
- [x] 4.3 Do not compute stronger validation in API; preserve backend-provided values.
- [x] 4.4 Extend `backend_nautilus/tests/test_api_backtest.py::test_run_result_includes_metadata_fields` or equivalent to assert new fields are surfaced.

## Phase 5: UI Confidence Display

- [x] 5.1 In `frontend/src/components/nautilus/NautilusPanel.jsx`, derive `resultClass`, `gateStatus`, and `cacheSource` from API result/metrics.
- [x] 5.2 Render a result class badge near execution mode and validation status.
- [x] 5.3 Add warning banner for `SCREENING`: cache screening must be validated with fresh Nautilus replay.
- [x] 5.4 Add warning banner for `EXPERIMENTAL`: result is not fully promoted for edge validation.
- [x] 5.5 Add warning banner or small label when `gateStatus === "untested"`.
- [x] 5.6 Include `cacheSource` in cache badge text when available.
- [x] 5.7 Keep UI as renderer only; do not upgrade/downgrade result class in frontend logic.

## Phase 6: Documentation Truth Alignment

- [x] 6.1 Update `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` with a current status matrix: `DONE`, `PARTIAL`, `PENDING`, `BLOCKED`.
- [x] 6.2 Update roadmap to show Phase 1 native backtest execution and Phase 2 gates/CI fixture are materially complete, while paper/live same-path and L2 remain pending.
- [x] 6.3 Update `docs/NAUTILUS_COMPLETION_PLAN.md` to distinguish compat simulator, native backtest event ledger, and live paper simulator/no exec client.
- [x] 6.4 Update `docs/NAUTILUS_BACKTESTER_USAGE.md` with result class definitions, gate summary metadata note, cache source definitions, and benchmark commands.
- [x] 6.5 Update `CLAUDE.md` only if current short status contradicts the new truth matrix.

## Phase 7: Benchmark Baseline Procedure

- [x] 7.1 Document bounded compat fresh replay command.
- [x] 7.2 Document bounded native fresh replay command.
- [x] 7.3 Document fidelity gate command with Nautilus venv.
- [x] 7.4 Document cache smoke/build/eval command if current cache path is safe enough to present as screening; otherwise explicitly mark cache benchmark as follow-up.
- [x] 7.5 Ensure benchmark docs do not instruct running a build.

## Phase 8: Verification

- [x] 8.1 Run `python -m pytest backend_nautilus/tests/test_api_backtest.py -q`.
- [ ] 8.2 Run `python -m pytest backend_nautilus/tests/test_run_fidelity_gates.py backend_nautilus/tests/test_run_backtest_nautilus.py -q`.
- [x] 8.3 Run `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe scripts/run_fidelity_gates.py`.
- [x] 8.4 Run a bounded compat fresh smoke if time budget allows.
- [x] 8.5 Run a bounded native fresh smoke if time budget allows.
- [x] 8.6 Inspect `git diff --stat`; if changed-line volume is too high, pause and propose split before continuing.
- [ ] 8.7 Manual UI check of `/nautilus` result badges/warnings if frontend server is available; otherwise document as follow-up.

---

## Acceptance Criteria Mapping

| AC | Covered by tasks |
|----|------------------|
| AC1 Docs status matrix | 6.1–6.5 |
| AC2 Gate summary env metadata | 1.1–1.4 |
| AC3 Wrong-env summary -> untested | 2.4, 2.7 |
| AC4 Valid failed gates still block | 2.5, 2.7 |
| AC5 Missing summary untested | 2.1, 2.7 |
| AC6 metrics result classification | 3.1–3.8 |
| AC7 cache -> SCREENING | 3.4–3.5, 3.8 |
| AC8 fresh runs not mislabeled screening | 3.6, 3.8 |
| AC9 API passthrough | 4.1–4.4 |
| AC10 UI warnings | 5.1–5.7 |
| AC11 Tests | 1.4, 2.7, 3.8, 4.4 |
| AC12 Existing API tests pass | 8.1 |
| AC13 Fidelity gates pass | 8.3 |

---

## Apply Notes

- Strict TDD is active by `openspec/config.yaml`.
- Start with tests for gate status/classification before implementation.
- Keep all changes out of legacy `backend/` unless a doc/status reference absolutely requires it.
- Do not run builds.
- Do not modify order/fill/indicator math.

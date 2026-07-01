# Tasks: Retire the legacy `use_nautilus=false` Generator path

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | PR1 ~230-280 (deletions dominate: 878-904, 1093-1194, 633-711 removed + guard/policy/test flips); PR2 ~90-130 |
| 400-line budget risk | Medium (both PRs individually under 400; combined change is well above) |
| Chained PRs recommended | Yes |
| Suggested split | PR1 (backend) -> PR2 (frontend, stacked on PR1) |
| Delivery strategy | ask-on-risk |
| Chain strategy | pending (ask user: stacked-to-main or feature-branch-chain) |

Decision needed before apply: Yes
Chained PRs recommended: Yes
Chain strategy: pending
400-line budget risk: Medium

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Backend routing retirement + guard + worker D5 guard + backend test flips + new guard test | PR 1 | Base: main (or tracker). Green-per-slice: routing + its tests ship together. |
| 2 | Frontend toggle removal + frontend test flip | PR 2 | Base: PR 1 branch. Depends on PR 1 (relies on backend default `true`). |

## Phase 1: Shared policy module (PR1)

- [x] 1.1 Create `backend/generator/engine_policy.py` with `LEGACY_ENGINE_RETIRED_MSG` constant and pure `is_legacy_engine_requested(use_nautilus: bool) -> bool` (returns `not use_nautilus`). No imports of routes/worker (avoid cycle).

## Phase 2: Backend route guard (PR1)

- [x] 2.1 In `backend/api/generator_routes.py`, import `LEGACY_ENGINE_RETIRED_MSG`/`is_legacy_engine_requested` from `backend.generator.engine_policy`. Add `_reject_legacy_engine_or_400(use_nautilus: bool) -> None` module-scope helper that raises `HTTPException(400, LEGACY_ENGINE_RETIRED_MSG)` when the flag requests legacy.
- [x] 2.2 In `start_run` (~717, AUTO): call `_reject_legacy_engine_or_400(body.use_nautilus)` immediately after the 409 in-progress check, before `engine = _get_engine()` (~730) — must precede `_current_run_id` mutation (745) and `save_manual_run_config` (807).
- [x] 2.3 In `run_manual` (~908, MANUAL): call the guard right after the 409 check block (~936), before `storage = _get_storage()` (937) — must precede `save_manual_run_config` (1018) and `_current_run_id` (1039).
- [x] 2.4 In the LLM run endpoint (~1739): call the guard right after the 409 check (~1758), before `run_config`/DB staging — must precede `save_llm_run` (1853) and `merge_run_config_json` (1855).
- [x] 2.5 Flatten the now-always-true `if body.use_nautilus:` preflight wrappers in AUTO (~735), MANUAL (~949), LLM (~1779) to unconditional blocks — drop the `if`, dedent body, keep every statement inside byte-for-byte identical.
- [x] 2.6 Flatten MANUAL's cache-coverage `if body.use_nautilus:` (~949) and SCREENING-metadata `if body.use_nautilus:` (~1002) to unconditional. Keep the 422 unsupported-indicator gate (955-970) intact; only remove the "Toggle the Nautilus engine OFF" phrasing from its `fix` message.

## Phase 3: Delete unreachable legacy fallthroughs (PR1)

- [x] 3.1 Grep-confirm `_run_in_background` (defined 562) has zero live callers besides the AUTO fallthrough being deleted (`rg "_run_in_background" backend/`). Record result in the PR description before proceeding to 3.2.
- [x] 3.2 In `start_run` (AUTO), delete the unreachable fallthrough after the Nautilus `return {...}` (~876): the WS-callback registration + `_run_in_background(config, anticipated_run_id)` task launch (894) + final return, lines ~878-904. Keep `_run_in_background`'s function definition (562) as dead code — deferred to D2.
- [x] 3.3 In `run_manual` (MANUAL), delete the legacy worker subprocess block at ~1093-1194: `worker_manual` `subprocess.Popen` (references `backend.generator.worker_manual`, 1095), `_watch_manual_subprocess`, and the final legacy return. This runs after the Nautilus early-return at ~1037-1091.
- [x] 3.4 Delete the entire dead function `_run_llm_in_background` (~633-711) — zero live callers per its own comment; it is the only site pinning `use_nautilus=False` (~646).
- [x] 3.5 Verify byte-for-byte: diff the surviving Nautilus early-return blocks (AUTO ~764-876, MANUAL ~1037-1091, LLM Nautilus worker spawn ~1874+) against the pre-change file — confirm zero statement changes inside those blocks (only the removed `if` wrapper differs). Do this as an explicit read/diff step, not an assumption.

## Phase 4: Worker-side D5 guard (PR1)

- [x] 4.1 In `backend/generator/worker.py`, after `storage` is constructed (~204, not at line 169 where it's not yet built), add: if `use_nautilus` (read at 169 from `config_payload.get("use_nautilus", True)`) is false, log an error, call `storage.mark_run_failed(run_id, LEGACY_ENGINE_RETIRED_MSG)`, and `return` without calling `engine.run_llm(use_nautilus=False)`. Import `LEGACY_ENGINE_RETIRED_MSG` from `backend.generator.engine_policy`.

## Phase 5: Backend tests — flip existing (PR1, TDD: write/flip before or with the code change)

- [x] 5.1 Flip `tests/test_nautilus_dispatch.py::test_dispatch_legacy_unchanged` (~87): assert `use_nautilus=false` returns HTTP 400, `subprocess.Popen` NOT called, `worker_manual` never appears in any spawned cmd.
- [x] 5.2 Flip `backend/tests/test_generator_nautilus_preflight.py::test_use_nautilus_false_skips_preflight` (~235): assert false returns 400, no coverage helper invoked, no Popen call.
- [x] 5.3 Flip `backend/tests/test_generator_nautilus_preflight.py` case at ~337: assert false returns 400 with nothing persisted to DB (no SCREENING metadata write).
- [x] 5.4 Update `backend/tests/generator/test_cribado_migration.py` (~137-138): keep the assertion that the `use_nautilus` Pydantic field still accepts `False` (backward-compat field parsing), but split/rewrite the second assertion so it no longer claims legacy routing is reachable — assert the route rejects it with 400 instead.

## Phase 6: Backend tests — new guard test (PR1, TDD RED before GREEN)

- [x] 6.1 RED: create `backend/tests/generator/test_legacy_engine_retired.py` with three test cases (all initially failing against pre-guard code): (a) `use_nautilus=false` body on `/run`, `/run-manual`, `/llm/runs` each returns HTTP 400 with `LEGACY_ENGINE_RETIRED_MSG` in the detail, and `subprocess.Popen`/`save_manual_run_config`/`save_llm_run` are NOT called (mock + `assert_not_called`); (b) a seeded `generator_runs` row with `config_json={"use_nautilus": false}` run through `worker.py`'s main path ends with `status='error'` and the retirement message, `engine.run_llm` NOT called; (c) `use_nautilus=true` (and field omitted) still spawns the Nautilus worker Popen with `.venv-nautilus` + `nautilus_batch_worker`, parity with existing `test_dispatch_nautilus_valid_venv`.
- [x] 6.2 GREEN: confirm 6.1 passes once Phases 1-4 are implemented (no separate code change should be needed if Phases 1-4 are correct).

## Phase 7: Backend verification (PR1 gate)

- [x] 7.1 Run `pytest backend/tests tests` — full suite green, including flipped tests (5.1-5.4), new guard test (6.1), and unchanged guard-rail tests: `test_backtest_determinism.py`, parity/fidelity tests, `test_dispatch_nautilus_valid_venv`, `test_dispatch_auto_nautilus_spawns_worker`, `test_use_nautilus_true_spawns_worker_per_iteration`, `test_missing_venv_*`.
- [x] 7.2 Confirm `tests/test_llm_nautilus_dispatch.py::test_legacy_path_unchanged_when_use_nautilus_false` (~246) is left AS-IS with an added comment noting it tests `StrategyIterator` internals (D2 deferred), not HTTP routing — do NOT flip it.

## Phase 8: Frontend toggle removal (PR2, stacked on PR1)

- [x] 8.1 In `ConfigPanel.jsx`, delete the `NautilusEngineToggle` component (~754-785).
- [x] 8.2 In `ConfigPanel.jsx`, delete both render sites of `NautilusEngineToggle`: LLM section (~929) and AUTO/MANUAL section (~2090-2091).
- [x] 8.3 In `ConfigPanel.jsx`, update `LLMConfigSection` (~787) to drop the `useNautilus`/`setUseNautilus` props (no more toggle to pass them to).
- [x] 8.4 In `ConfigPanel.jsx`, remove `const [useNautilus, setUseNautilus] = useState(true)` (~1503).
- [x] 8.5 In `ConfigPanel.jsx`, update request bodies (~1598, ~1622) to omit `use_nautilus` entirely (backend Pydantic default is `True`) rather than sending it explicitly.
- [x] 8.6 In `ConfigPanel.jsx`, change the `startLLMRun(useNautilus)` call (~1576) to `startLLMRun()`.
- [x] 8.7 In `frontend/src/hooks/useGenerator.js`, change `startLLMRun: async (useNautilus = true)` (~613) to `startLLMRun: async ()`; drop `use_nautilus: useNautilus` from the payload (~679).
- [x] 8.8 In `CachePanel.jsx`, reword the copy-only reference to the flag ("Generator /run use_nautilus=true", ~446) to "Generator screening (Nautilus)" — no toggle logic here, text edit only. Keep the Nautilus cache build panel (still required for Cribado).

## Phase 9: Frontend test flip (PR2)

- [x] 9.1 Flip `NautilusScreening.test.jsx` (~195-274): delete the "toggle OFF sends use_nautilus:false" test case; assert the default submitted payload always uses Nautilus with no toggle interaction available in the DOM.

## Phase 10: Frontend verification (PR2 gate)

- [x] 10.1 Run `cd frontend && npm test` — full suite green, including the flipped test (9.1). Result: 16 test files passed, 124 tests passed, 0 failures.

## Notes / explicitly out of scope

- D2 (physical deletion of `worker_manual.py`, and the legacy branches in `engine.py`/`iterator.py`'s `StrategyIterator`) is a separate future change — not a task here.
- `_run_in_background` function definition and `worker_manual.py` module remain as dead code post-PR1, pending D2.

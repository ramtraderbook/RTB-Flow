# Design: Retire the legacy `use_nautilus=false` Generator path

Grounded in the real code (line numbers as of this change's base commit). This
is the HOW for the proposal `retire-legacy-use-nautilus-flag`. Routing
retirement + loud rejection ONLY; physical deletion of legacy engine code is
deferred (D2, out of scope).

## 1. Architecture approach

Pattern: **single choke-point guard + unconditional Nautilus dispatch**.

Today each of the three dispatch endpoints (`/run` AUTO, `/run-manual` MANUAL,
`/llm/runs` LLM) is a `if body.use_nautilus: <nautilus early-return> ... <legacy
fallthrough>` fork. The design collapses each fork to: **guard at the top →
Nautilus block runs unconditionally → legacy fallthrough deleted.**

There are exactly TWO places `use_nautilus` becomes a routing decision:
1. **Request time** — `body.use_nautilus` in the three FastAPI routes (D1).
2. **Run time** — `config_payload.get("use_nautilus")` re-read from the persisted
   `generator_runs.config_json` inside the LLM subprocess `worker.py:169` (D5).

Both must converge on ONE rule: *legacy engine requested → fail loud, never
route to legacy*. HTTP context returns 400; subprocess context marks the run
failed with the same message (a subprocess cannot return HTTP).

### Shared guard (new)

Add to `backend/api/generator_routes.py` (module scope, near the Pydantic models):

```python
LEGACY_ENGINE_RETIRED_MSG = (
    "Legacy engine retired: Nautilus (Cribado) is the only screening engine. "
    "use_nautilus=false is no longer a valid routing option. Remove the flag or "
    "set it to true. See docs/NAUTILUS_STATUS.md."
)

def _reject_legacy_engine_or_400(use_nautilus: bool) -> None:
    """Fail loud (HTTP 400) when the retired legacy engine is requested.
    MUST be called at the top of every dispatch endpoint, BEFORE any DB write
    or run-state (`_current_run_id`) mutation."""
    if not use_nautilus:
        raise HTTPException(status_code=400, detail=LEGACY_ENGINE_RETIRED_MSG)
```

Rationale for a shared helper over inline per-branch checks: one message, one
status code, one behavior across AUTO/MANUAL/LLM; the tasks/tests assert against
a single constant; and no drift risk between the three endpoints. Inline
per-branch was rejected — it duplicates the message three times and invites
divergence.

## 2. Insertion points (exact, guard fires BEFORE any mutation)

| Endpoint | Function | Guard insertion | First mutation it must precede |
|----------|----------|-----------------|-------------------------------|
| `/run` (AUTO) | `start_run` (~717) | Immediately after the `409` in-progress check, before `engine = _get_engine()` (~730) | `_current_run_id = anticipated_run_id` (745), `save_manual_run_config` (807) |
| `/run-manual` (MANUAL) | `run_manual` (~907) | Right after the `409` check block (~936), before `storage = _get_storage()` (937) | `save_manual_run_config` (1018), `_current_run_id` (1039) |
| `/llm/runs` (LLM) | LLM run endpoint (~1739) | Right after the `409` check (~1758), before `run_config`/DB staging | `save_llm_run` (1853), `merge_run_config_json` (1855) |

Because the guard runs first, the existing venv/cache preflight blocks
(`if body.use_nautilus:` at 735 / 949 / 1779) become **dead conditionals** whose
predicate is now always true. Simplify each from `if body.use_nautilus:` to an
unconditional block (drop the `if`, dedent the body). This is the "byte-for-byte
Nautilus behavior" requirement: the STATEMENTS inside stay identical; only the
always-true guard wrapper is removed.

## 3. What is deleted vs preserved

### Deleted (legacy routing only)

- **D1/AUTO**: nothing to delete in `/run` besides the `if body.use_nautilus:`
  wrapper — AUTO's legacy path is the in-process `_run_in_background` fallthrough
  at 878-904. After the guard, that fallthrough is unreachable. Keep the function
  definition (deferred D2) but the fallthrough code after the Nautilus
  `return {...}` (876) is now dead. Since Nautilus always returns at 870-876,
  lines 878-904 become unreachable — delete the unreachable AUTO fallthrough
  (the WS-callback registration + `_run_in_background` task launch + final
  `return`). `_run_in_background` itself is retained (deferred D2; still
  referenced only by dead code path — verify with grep, if zero live callers it
  MAY be left as dead code for the D2 follow-up).
- **D1/MANUAL**: delete the **legacy worker subprocess block** at 1093-1194 (the
  `worker_manual` `subprocess.Popen`, `_watch_manual_subprocess`, final return).
  After the Nautilus early-return at 1086-1091 this whole tail is legacy-only.
- **D3**: delete the entire dead function `_run_llm_in_background`
  (633-711). Grep confirms **zero callers**; its own comment declares it unused
  and it is the only site pinning `use_nautilus=False` (646). Deleting the whole
  function is cleaner than editing the pin and removes the last in-process legacy
  LLM path.
- **MANUAL SCREENING-metadata `if body.use_nautilus:` at 1002** and the
  **cache-coverage `if body.use_nautilus:` at 949** — flatten to unconditional
  (Nautilus is always on). The 422 unsupported-indicator gate inside (955-970)
  stays; only remove its "Toggle the Nautilus engine OFF" phrasing in the `fix`
  message (that instruction is now impossible).

### Preserved BYTE-FOR-BYTE (inviolable)

- Both Nautilus early-return blocks: AUTO 764-876, MANUAL 1037-1091, and the LLM
  Nautilus worker spawn (1874+). The statements inside are untouched; only the
  now-always-true `if body.use_nautilus:` predicate wrapper is removed.
- `_launch_nautilus_worker`, `_get_nautilus_venv_python`,
  `_ensure_nautilus_cache_coverage_or_400`, the SCREENING metadata dict, fees_pct
  staging, fitness-filter forwarding — all unchanged.
- `engine.run_llm(..., use_nautilus: bool = True)` default stays True. The
  legacy branch inside `StrategyIterator` (`iterator.py:1563`,
  `_use_nautilus`) is NOT touched — deferred D2. It simply becomes unreachable
  from routing.
- SCREENING → VALIDATED promotion gates: untouched.

## 4. D5 — run-time read of persisted config

Read site: `backend/generator/worker.py:169`
`use_nautilus = bool(config_payload.get("use_nautilus", True))`.

This subprocess consumes the persisted `generator_runs.config_json`. A run saved
BEFORE this change with `use_nautilus=false` could still be picked up here. It
cannot raise HTTP 400 (no request context), so the subprocess-equivalent of the
loud rejection is: **mark the run failed with `LEGACY_ENGINE_RETIRED_MSG` and
return WITHOUT calling `engine.run_llm(use_nautilus=False)`.**

Insertion in `worker.py`, right after line 169 (before building
`DesignerConfig`):

```python
if not use_nautilus:
    logger.error("Run %s persisted with use_nautilus=false — legacy engine retired.", run_id)
    await storage.mark_run_failed(run_id, LEGACY_ENGINE_RETIRED_MSG)  # or direct UPDATE if storage not yet built
    return
```

Note: at line 169 `storage` is not yet constructed (built at 204). Two options:
(a) move the guard just after storage is built (~205), before the watcher/loop;
or (b) do a direct `UPDATE generator_runs SET status='error', error_message=?`
on the already-open `conn`. Prefer (a) for reuse of `mark_run_failed`. Import
`LEGACY_ENGINE_RETIRED_MSG` from `backend.api.generator_routes` OR (cleaner) move
the constant to a small shared module `backend/generator/engine_policy.py` and
import from both route + worker to avoid a route→worker import cycle. **Design
decision: introduce `backend/generator/engine_policy.py` holding
`LEGACY_ENGINE_RETIRED_MSG` and a pure `is_legacy_engine_requested(flag)->bool`;
routes and worker both import it.** This keeps the single-rule contract without
coupling the worker to the FastAPI module.

`worker_manual.py` (legacy manual worker) is NO LONGER spawned after D1/MANUAL
deletion, so it needs no read-time guard; it becomes dead code for the D2
follow-up.

## 5. Frontend (D4)

- **`ConfigPanel.jsx`**:
  - Delete `NautilusEngineToggle` component (754-785).
  - Delete both render sites: LLM (929) and AUTO/MANUAL (2090-2091).
  - `LLMConfigSection` (787): drop `useNautilus`/`setUseNautilus` props and the
    `<NautilusEngineToggle .../>` at 928-929.
  - Remove state `const [useNautilus, setUseNautilus] = useState(true)` (1503).
  - Request bodies (1598, 1622): stop sending `use_nautilus` (rely on backend
    default `True`) — or send `use_nautilus: true` explicitly. **Decision: omit
    the field**; backend Pydantic default is `True`, so omission = Nautilus and
    can never trip the 400 guard. Fewer moving parts, no dead prop threading.
  - `startLLMRun(useNautilus)` call at 1576 → `startLLMRun()`.
- **`useGenerator.js`**: `startLLMRun: async (useNautilus = true)` (613) →
  `startLLMRun: async ()`; drop `use_nautilus: useNautilus` from the payload
  (679). Backend default handles it.
- **`CachePanel.jsx`**: no toggle here. Only copy references the flag ("Generator
  /run use_nautilus=true", 446). Reword to "Generator screening (Nautilus)" —
  the Nautilus cache build panel STAYS (cache is still required for Cribado).
  Minimal copy-only edit.

UI result: no engine choice anywhere; the generator always screens with
Nautilus. This matches `docs/FRONTEND_STYLE_GUIDE.md` (no new colors/TF rules
touched — pure element removal).

## 6. Test strategy

### Flip (assert 400 / retirement instead of legacy dispatch)

| Test | Currently asserts | Change |
|------|-------------------|--------|
| `tests/test_nautilus_dispatch.py::test_dispatch_legacy_unchanged` (87) | `use_nautilus=false` spawns `worker_manual`, Popen called | 400 returned, Popen NOT called, `worker_manual` never in cmd |
| `backend/tests/test_generator_nautilus_preflight.py::test_use_nautilus_false_skips_preflight` (235) | false skips preflight, legacy works | false → 400, no coverage helper, no Popen |
| `backend/tests/test_generator_nautilus_preflight.py` 3d (337) | false injects no SCREENING metadata (legacy) | false → 400, nothing persisted |
| `backend/tests/generator/test_cribado_migration.py` (137-138) | "Legacy path must remain accessible via use_nautilus=false" (Pydantic field accepts False) | Keep field-accepts-False assertion (D1 backward-compat) BUT rewrite message/intent: field still parses, routing REJECTS it. Split into two asserts if needed. |

### Iterator-level unit test (leave as-is, annotate)

`tests/test_llm_nautilus_dispatch.py::test_legacy_path_unchanged_when_use_nautilus_false`
(246) tests `StrategyIterator(use_nautilus=False)` INTERNALS, not routing. Since
D2 (deleting iterator legacy branch) is deferred, that branch still exists. Keep
the test (documents deferred dead code) with a comment noting routing can no
longer reach it. Do NOT flip — it is not an HTTP dispatch test.

### New test — proves the guard (add `backend/tests/generator/test_legacy_engine_retired.py`)

Three assertions, one per rule:
1. **body-false → 400**: POST `/run`, `/run-manual`, `/llm/runs` with
   `use_nautilus=false` → HTTP 400, detail contains the retirement message,
   `subprocess.Popen` NOT called, `save_manual_run_config`/`save_llm_run` NOT
   called (mock + assert_not_called → proves guard fires before DB write).
2. **saved-config-false → loud fail (D5)**: seed a `generator_runs` row with
   `config_json={"use_nautilus": false}`, run `worker.py` main → run ends
   `status='error'` with the retirement message, `engine.run_llm` NOT called.
3. **true → Nautilus unchanged**: `use_nautilus=true` (or omitted) → Nautilus
   worker Popen called with `.venv-nautilus` + `nautilus_batch_worker` (parity
   with existing `test_dispatch_nautilus_valid_venv`).

### Guard rails that MUST stay green (unchanged)

`test_backtest_determinism.py`, parity/fidelity tests, and all existing Nautilus
dispatch tests (`test_dispatch_nautilus_valid_venv`,
`test_dispatch_auto_nautilus_spawns_worker`,
`test_use_nautilus_true_spawns_worker_per_iteration`, `test_missing_venv_*`).
These are the guard that Nautilus dispatch is byte-for-byte intact.

Run scope: `pytest backend/tests tests` (both trees) + `cd frontend && npm test`.

## 7. PR slicing (auto-chain) — revised for green-per-slice CI

The proposal's 3-way split (backend / frontend / tests) would leave CI RED
between slices because backend routing tests fail the instant routing changes.
**Design refinement: co-locate each layer's test flips with that layer's code so
every PR is independently green.**

### PR1 — backend routing retirement + guard (+ backend test flips)
- **Files**: `backend/api/generator_routes.py`, `backend/generator/worker.py`,
  new `backend/generator/engine_policy.py`; flip `tests/test_nautilus_dispatch.py`,
  `backend/tests/test_generator_nautilus_preflight.py`,
  `backend/tests/generator/test_cribado_migration.py`; add
  `backend/tests/generator/test_legacy_engine_retired.py`.
- **Start**: add `engine_policy.py` + guard helper. **Finish**: all three routes
  guarded, legacy branches deleted, worker D5 guard, tests flipped + new test.
- **Verify**: `pytest backend/tests tests` green; parity/determinism green.
- **Rollback**: revert PR1 commit — legacy code still physically present, so
  routing returns to prior behavior exactly.

### PR2 — frontend toggle removal (+ frontend test flip)
- **Files**: `ConfigPanel.jsx`, `useGenerator.js`, `CachePanel.jsx`,
  `NautilusScreening.test.jsx`.
- **Start**: remove `NautilusEngineToggle` + state/props. **Finish**: no engine
  choice in UI; payloads omit `use_nautilus`; `NautilusScreening.test.jsx`
  asserts default Nautilus payload with no toggle interaction (delete the
  "toggle OFF sends use_nautilus:false" case at 195-274).
- **Verify**: `cd frontend && npm test` green.
- **Rollback**: revert PR2 commit; backend already tolerates omitted flag =
  default true, so frontend revert is independent.

D2 (physical deletion of `worker_manual.py` + `engine.py`/`iterator.py` legacy
branches) = separate future change, not in this chain.

Chain target: per session `chain_strategy`. PR1 → main (or tracker), PR2 stacked
on PR1. PR1 is the dependency (frontend omitting the flag relies on backend
default, which PR1 leaves intact). Conventional commits, no Co-Authored-By, no
build after changes.

## 8. ADR-style decisions

- **ADR-1 Shared guard + policy module over inline checks.** One rule, one
  message, no route/worker import cycle. Rejected: inline per-branch (3x
  duplication, drift), constant in route module imported by worker (cycle risk).
- **ADR-2 Keep the `use_nautilus` field, reject the value.** Backward-compat for
  saved config contracts; loud 400 over silent-coerce (a silent behavior change
  in a trading system is unacceptable) and over field removal (breaks persisted
  configs). Matches proposal D1.
- **ADR-3 D5 subprocess parity via `mark_run_failed`.** The worker can't return
  HTTP; the equivalent loud failure is a failed run with the same message.
  Rejected: silently coercing to Nautilus (hides that a stale config exists) and
  running legacy (the exact foot-gun we're removing).
- **ADR-4 Frontend omits the flag rather than sending true.** Fewer moving
  parts; backend default is the single source of truth; impossible to trip the
  guard from the happy-path UI.
- **ADR-5 Green-per-slice PR boundaries (2 PRs, not 3).** Test flips travel with
  their layer so CI never goes red mid-chain. Refines the proposal's 3-way split.

## 9. Risks / open items

- **Unreachable-code cleanliness (AUTO fallthrough / `_run_in_background`).**
  After the guard, AUTO's in-process fallthrough is dead. Decide in tasks: delete
  the unreachable AUTO tail now vs leave for D2. Recommendation: delete the
  unreachable tail (it's routing), keep `_run_in_background`/`worker_manual.py`
  (engine code) for D2. Verify with grep for live callers before deleting.
- **`engine_policy.py` import direction.** Confirm no circular import when
  `worker.py` and `generator_routes.py` both import it (it depends on nothing).
- **D5 storage availability at guard time.** `storage` is built at worker.py:204;
  place the D5 guard after that (or use the open `conn` directly). Low risk.
- **Nautilus parity accidental touch.** Mitigated by byte-for-byte preservation +
  existing dispatch/parity/determinism tests as the green gate.

# Tasks: nautilus-generator-integration (WU 3.6)

> Capability: nautilus-generator-screening
> Artifact store: hybrid
> Delivery strategy: ask-on-risk | Chain strategy: stacked-to-main (pending confirmation)

---

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~450–490 (new file ~150 + tests ~120 + routes ~80 + storage ~35 + frontend ~60 + fitness ~5 + config ~5) |
| 400-line budget risk | High |
| Chained PRs recommended | Yes |
| Suggested split | PR1 → backend infrastructure + worker + tests · PR2 → routes dispatch + frontend |
| Delivery strategy | ask-on-risk |
| Chain strategy | stacked-to-main (pending user confirmation) |

Decision needed before apply: Yes
Chained PRs recommended: Yes
Chain strategy: stacked-to-main
400-line budget risk: High

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | config constant + FitnessResult model + DB migration v11 + nautilus_batch_worker + worker tests | PR1 | Base: feat/nautilus-testnet-execution; fully self-contained; no frontend change |
| 2 | routes dispatch (use_nautilus flag + Popen + venv validation) + dispatch tests + frontend toggle + SCREENING badge | PR2 | Base: PR1 branch; depends on worker + migration being merged |

---

## Phase 1: Foundation — Config, Model, DB Migration

> Spec: R7 (DB migration), R3/R4 (FitnessResult model), R2 (venv config)
> Test runner: `pytest tests` (root tests/, default venv)

- [x] 1.1 Add `NAUTILUS_VENV_PATH: str = ""` fallback constant to `backend/config.py`; value is empty string (triggers "missing" error path at dispatch time, not import time).
- [x] 1.2 Add `result_class: str = "LEGACY"` field to `FitnessResult` dataclass in `backend/generator/fitness.py` (append after existing fields; default LEGACY preserves legacy behavior).
- [x] 1.3 Add migration v11 to `backend/generator/storage.py`: idempotent `ALTER TABLE generator_strategies ADD COLUMN result_class TEXT DEFAULT 'LEGACY'` using the `_get_table_columns` pattern (storage.py:291–308); bump `SCHEMA_VERSION` to 11; extend `save_run` INSERT/columns list to include `result_class`.
- [x] 1.4 **RED test** (`pytest tests`): 7 tests in `tests/test_fitness_result_class.py` — RED confirmed before implementation.
- [x] 1.5 **GREEN**: 7/7 green. Legacy regression: 183 passed (11 pre-existing failures unchanged).

---

## Phase 2: Nautilus Batch Worker

> Spec: R2 (venv isolation), R3 (batch eval + metric adapter), R4 (SCREENING), R5 (no fallback)
> Test runner: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest`

- [x] 2.1 Create `backend_nautilus/generator/__init__.py` if absent (empty; makes the package importable under .venv-nautilus).
- [x] 2.2 **RED test** (`.venv-nautilus` runner) — 5 tests in `backend_nautilus/tests/test_nautilus_batch_worker.py` — RED confirmed before worker creation.
- [x] 2.3 **RED test** confirmed (ModuleNotFoundError on nautilus_batch_worker).
- [x] 2.4 Create `backend_nautilus/generator/nautilus_batch_worker.py` (~200 lines): uses sqlite3 (aiosqlite not in .venv-nautilus); adapts avg_duration→avg_duration_seconds at boundary; result_class="SCREENING" inviolable; CacheMissError/CacheStaleError → mark_run_failed("NAUTILUS_CACHE_MISSING: …") → sys.exit(1).
- [x] 2.5 **GREEN**: 5/5 worker tests green under .venv-nautilus. Legacy: 183 passed (11 pre-existing failures unchanged).

---

## Phase 3: Routes Dispatch

> Spec: R1 (dispatch on flag), R2 (venv validation → clear error), R6 (legacy unchanged)
> Test runner: `pytest tests` (root tests/, default venv)

- [x] 3.1 Add `use_nautilus: bool = False` to `RunBody` and `RunManualBody` in `backend/api/generator_routes.py`.
- [x] 3.2 In `/run` and `/run-manual` handlers: when `use_nautilus=True`, stage `generated_strategies: [{name, yaml}]` into the new `generator_runs.config_json` for the created run_id; resolve venv python path from `config.NAUTILUS_VENV_PATH`; if path is empty or non-existent → return HTTP 400 with `"NAUTILUS_VENV_PATH not configured or not found"`; spawn `subprocess.Popen([venv_python, "-m", "backend_nautilus.generator.nautilus_batch_worker", str(run_id), "--db-path", db_path, "--cache-dir", cache_dir], …)` mirroring the manual worker Popen/watcher pattern (~:684-784). No changes to the `use_nautilus=False` branch.
- [x] 3.3 **RED test** (`pytest tests`): `test_dispatch_legacy_unchanged` — POST `/run` with `use_nautilus=False` (or absent); mock legacy worker; assert Nautilus Popen NOT called, legacy path invoked, no `backend_nautilus` symbol imported at module level (`"backend_nautilus" not in sys.modules` after import of `generator_routes`).
- [x] 3.4 **RED test** (`pytest tests`): `test_dispatch_nautilus_valid_venv` — set `config.NAUTILUS_VENV_PATH` to a mock path (patched to exist); POST `/run` with `use_nautilus=True`; assert `subprocess.Popen` called with correct args (`-m backend_nautilus.generator.nautilus_batch_worker`, correct `run_id`, `--db-path`, `--cache-dir`).
- [x] 3.5 **RED test** (`pytest tests`): `test_dispatch_nautilus_missing_venv` — set `NAUTILUS_VENV_PATH` to `""` or non-existent path; POST `/run` with `use_nautilus=True`; assert HTTP 400 / error body contains `"NAUTILUS_VENV_PATH"`, Popen NOT called.
- [x] 3.6 **GREEN**: implement 3.2 until 3.3–3.5 pass. Confirm full legacy regression green (`pytest tests`).

---

## Phase 4: Frontend Toggle and SCREENING Badge

> Spec: R4 (SCREENING indicator + promotion note), R1 (use_nautilus flag in request body)
> Test runner: `cd frontend && npm test` (Vitest)

- [x] 4.1 Add `useNautilus` boolean state to the Generator config panel (auto + manual modes): checkbox labeled **"Use Nautilus engine"** with helper text **"Requires pre-built Nautilus cache"**; default unchecked.
- [x] 4.2 Pass `use_nautilus: useNautilus` in the `POST /api/generator/run` and `POST /api/generator/run-manual` request bodies from the frontend.
- [x] 4.3 Add SCREENING badge to Generator results rows: when `result.result_class === "SCREENING"`, render an amber/orange badge with label **"SCREENING"** + tooltip **"Finalist? Run run_backtest_nautilus.py for a fresh full replay before promotion."** Legacy rows (`result_class` absent or `"LEGACY"`) show no badge.
- [x] 4.4 Smoke-test checklist (manual): toggle visible on config panel for both auto + manual modes; badge renders correctly on mock SCREENING result; legacy result shows no badge; unchecked toggle → `use_nautilus` not sent or sent as `false`.

---

## Dependency Graph

```
1.1 → 1.2 → 1.4 → 1.5
1.3 → 1.4
1.5 → 2.2 → 2.4 → 2.5
      2.3 → 2.4
2.5 → 3.1 → 3.2 → 3.3–3.6
3.6 → 4.1 → 4.2 → 4.3 → 4.4
```

Phases 1 tasks run sequentially (each feeds the next). Worker tests (Phase 2) can be written in parallel with the worker implementation. Frontend (Phase 4) can start once Phase 3 routes are done.

---

## Spec Traceability

| Task(s) | Spec Requirement |
|---------|-----------------|
| 1.1, 3.2, 3.5 | R2 — venv isolation + clear error |
| 1.2, 2.4 | R3 — metric adapter; R4 — SCREENING tag |
| 1.3, 1.4 | R7 — DB additive migration |
| 2.2–2.5 | R3 — batch eval; R4 — SCREENING; R5 — no silent fallback |
| 3.1–3.6 | R1 — dispatch on flag; R6 — legacy unchanged |
| 4.1–4.4 | R4 — SCREENING UI indicator + promotion note |

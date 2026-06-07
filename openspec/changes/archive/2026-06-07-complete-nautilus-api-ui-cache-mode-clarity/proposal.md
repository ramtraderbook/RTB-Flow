# Proposal: Complete Nautilus API/UI Cache Mode Clarity

**Change ID:** `complete-nautilus-api-ui-cache-mode-clarity`
**Date:** 2026-06-06
**Mode:** SDD interactive, OpenSpec + Engram requested
**Slice:** B — API/UI mode selector, provenance labels, result comprehension
**Owner:** RTB-Flow v1.0 / Nautilus canonical backend
**Upstream slice:** `complete-nautilus-cache-consolidation-and-screening-benchmarks` (Slice A — backend/CLI cache contract)

---

## 1. Intent

Eliminate the API/UI capability-exposure mismatch left over from Slice A so operators can:

- explicitly request one of the three cache modes (`none`, `nautilus_native`, `legacy`) from the UI;
- see unmistakable cache provenance and result classification in the result surface;
- understand that **any** cache result — nautilus-native or legacy bridge — is `SCREENING` and must be re-validated with fresh Nautilus replay before claiming edge.

Slice B is the user-facing complement to Slice A's backend/CLI cache contract. It must not modify cache storage, cache keys, replay, indicators, fills, or any other trading-decision logic.

---

## 2. Problem statement and current-state truth

Slice A successfully aligned the **CLI** and **backend cache contract** for `--use-nautilus-cache` and preserved `--use-indicator-cache` as the legacy bridge. The result metadata (`result_class`, `cache_source`, `cache_stats`) is now stable and trustworthy.

What was **not** shipped in Slice A is the API/UI surface that operators actually use day to day. Exploration of the current state shows:

| Capability | CLI | API | UI |
|---|---|---|---|
| No cache (fresh replay) | ✅ default | ✅ default | ✅ default |
| Nautilus-native cache (`--use-nautilus-cache`, SCREENING-only, strict) | ✅ | ❌ no field, no path | ❌ no control |
| Legacy bridge (`--use-indicator-cache`, mixed semantics) | ✅ | ✅ `use_indicator_cache: bool` | ✅ unlabeled checkbox |

Concrete current-state facts (verified against the working tree):

- `backend_nautilus/api/backtest_routes.py` `RunBody` exposes only `use_indicator_cache: bool = False` and never adds `--use-nautilus-cache` or `--cache-dir` to the subprocess command (`api/backtest_routes.py:432`, `595`).
- `frontend/src/components/nautilus/NautilusPanel.jsx` renders a single checkbox labeled "use indicator cache" (`NautilusPanel.jsx:832`) bound to a `useIndicatorCache` state (`373`) that maps straight to the legacy-only API field (`530`).
- The UI cache badge (`NautilusPanel.jsx:586-594`) branches on `cache_stats.cache_mode === 'nautilus_native'`, but the API cannot request that mode, so the nautilus-native badge path is dead code from the user's perspective.
- The SCREENING warning banner (`948-952`) is generic and does not distinguish nautilus-native from legacy provenance, so operators cannot tell whether the cache they used was the canonical (strict) path or the legacy (lenient) path.
- Nautilus-native cache hard-requires `execution_mode == "compat_fixed_slippage"`, but neither the API nor the UI validates that constraint at request time.

The net effect: an operator who only uses the UI cannot reach the canonical Nautilus-native cache, cannot tell which cache system a given run used, and is exposed to false-confidence risk because the single "use indicator cache" checkbox mixes two semantically different systems behind one label.

---

## 3. Proposal question round

Interactive proposal mode normally pauses here for the user to answer. As a delegated SDD PROPOSAL phase agent, the parent has not injected user answers for this slice. The proposal proceeds with the conservative assumptions below and exposes the open product decisions as a question round for the user/parent to ratify or correct before `sdd-spec` begins.

### Open product questions

1. **Backward compatibility window** — Should `use_indicator_cache: true` keep working indefinitely, keep working with a deprecation header/warning, or be removed in Slice B?
2. **UI label tone** — Should the cache mode selector use the literal names (`nautilus_native`, `legacy`, `none`) or product labels like "Canonical cache (Nautilus-native, SCREENING only)" / "Legacy bridge (compatibility)" / "No cache (fresh replay)"?
3. **Validation strictness in the UI** — Should the UI **block** a `nautilus_native` request when `execution_mode !== "compat_fixed_slippage"`, or only show a danger banner and let the API reject?
4. **Cache directory default in the UI** — Should the UI pre-fill `data/nautilus_indicator_cache/btcusdt_precise` when the user picks `nautilus_native`, or leave it blank and rely on the CLI default?
5. **Provenance depth in the result badge** — Should the badge stay a single short string, or should hovering/clicking expand to show `cache_source`, `cache_mode`, `validated_dates`, `days_cached / days_total`, and `elapsed_s`?
6. **Legacy bridge visibility** — Should `legacy` be visible in the default ADVANCED view, hidden behind a "Show legacy compatibility options" toggle, or kept labeled as deprecated?

### Current assumptions (binding unless the user overrides)

- **Backward compatibility:** keep `use_indicator_cache: true` working, map it to `cache_mode="legacy"` server-side, and document it as legacy bridge. Do not remove the field in Slice B.
- **UI labels:** use product labels in the selector (option text shows what the user is choosing, e.g. "Nautilus-native cache (SCREENING only)"), and keep the internal enum value identical to the API field.
- **UI validation:** show a danger banner for incompatible combinations, but let the API be the source of truth and return 400 if the request is illegal. Do not block button clicks; preserve operator intent.
- **Cache directory default:** pre-fill the default in the UI input when `cache_mode === "nautilus_native"` so the operator can see what will be used; let the CLI default take over if the field is left empty.
- **Provenance depth:** keep the badge short by default; add a `title=` tooltip (and a small expandable "details" line) that exposes the full provenance payload — no new modal.
- **Legacy visibility:** keep `legacy` visible in ADVANCED with a "(legacy bridge)" suffix; do not add a new visibility toggle in this slice.

These are deliberately conservative and minimize diff size. If the user prefers stricter or more aggressive answers, Slice B scope can be adjusted in `sdd-spec`.

---

## 4. Scope for Slice B

### In scope

#### 4.1 API: explicit cache mode selector

Files: `backend_nautilus/api/backtest_routes.py`.

- Add to `RunBody`:
  - `cache_mode: Literal["none", "nautilus_native", "legacy"] = "none"`
  - `cache_dir: Optional[str] = None` (only meaningful when `cache_mode == "nautilus_native"`)
- Keep `use_indicator_cache: bool = False` for backward compatibility. Mark it deprecated in the field docstring.
- Resolution rule at request time:
  - If `use_indicator_cache is True` and `cache_mode == "none"` → coerce to `cache_mode = "legacy"`. Emit a `Deprecation` warning header.
  - If `use_indicator_cache is True` and `cache_mode != "none"` → 400 (conflicting cache selection).
  - If `cache_mode == "nautilus_native"` and `execution_mode != "compat_fixed_slippage"` → 400 with a clear error message.
- Subprocess command construction:
  - `cache_mode == "nautilus_native"` → add `--use-nautilus-cache` and, if `cache_dir` provided, `--cache-dir <path>`.
  - `cache_mode == "legacy"` → add `--use-indicator-cache` (do not pass `--cache-dir`).
  - `cache_mode == "none"` → do not add any cache flag.
- Persist the resolved `cache_mode` and resolved `cache_dir` on the run record so the result endpoint can report provenance even if the request body is lost.

#### 4.2 API tests: cache mode coverage

Files: `backend_nautilus/tests/test_api_backtest.py`.

New test cases (no changes to existing fixtures other than what is needed):

- `cache_mode="none"` (default) → no cache flag in subprocess command.
- `cache_mode="nautilus_native"` → `--use-nautilus-cache` is passed.
- `cache_mode="nautilus_native"` + `cache_dir="/custom/path"` → both `--use-nautilus-cache` and `--cache-dir /custom/path` are passed.
- `cache_mode="legacy"` → `--use-indicator-cache` is passed; `--cache-dir` is **not** passed.
- `cache_mode="nautilus_native"` + `execution_mode="nautilus_trade_fill"` → 400 with explanatory error.
- `use_indicator_cache=True` + `cache_mode="none"` (default) → resolves to `legacy` and emits `Deprecation` header.
- `use_indicator_cache=True` + `cache_mode="nautilus_native"` → 400 (conflicting selection).
- `use_indicator_cache=True` + `cache_mode="legacy"` → behaves like `cache_mode="legacy"`.

#### 4.3 UI: cache mode selector with provenance labels

Files: `frontend/src/components/nautilus/NautilusPanel.jsx`.

- Replace the single "use indicator cache" checkbox with a three-option selector in the ADVANCED section:
  - `none` → "No cache (fresh replay)"
  - `nautilus_native` → "Nautilus-native cache (SCREENING only)"
  - `legacy` → "Legacy indicator cache (bridge, deprecated)"
- Add a `cacheDir` text input shown only when `cache_mode === "nautilus_native"`. Pre-fill with the canonical default and disable when not in `nautilus_native` mode.
- Add a danger banner when `cache_mode === "nautilus_native"` and `execution_mode !== "compat_fixed_slippage"`. The banner must be visible at request-build time, not only after a 400 from the API.
- Update the request body builder to send `cache_mode` and `cache_dir` instead of the legacy `use_indicator_cache` field. Keep the legacy field in the body only if `use_indicator_cache === true` to preserve backward compatibility for older backends.
- Disable the selector (and the legacy checkbox fallback if retained) while a run is in flight.

#### 4.4 UI: provenance-rich cache badge

Files: `frontend/src/components/nautilus/NautilusPanel.jsx`.

- Distinguish cache source in the badge text:
  - `cache_source === "nautilus_native"` → "Cache: Nautilus-native (SCREENING) · N/N days · Xs".
  - `cache_source === "legacy_indicator_bridge"` → "Cache: legacy bridge · N/N days".
  - Otherwise → "Cache: <source>" (fallback).
- Attach a `title=` tooltip on the badge that lists `cache_source`, `cache_mode`, `validated_dates` (joined), `missing_dates` (joined, if any), and `elapsed_s`.
- Keep the badge inside the existing `S.tag('info')` styling. No new modal, no new component.

#### 4.5 UI: SCREENING warning with provenance

Files: `frontend/src/components/nautilus/NautilusPanel.jsx`.

- Update the existing SCREENING banner so its text reflects the actual cache source:
  - `nautilus_native` → "⚠ Nautilus-native cache screening result — validate candidates with fresh Nautilus replay before claiming edge."
  - `legacy_indicator_bridge` → "⚠ Legacy cache screening result (bridge, lenient validation) — rebuild with `--use-nautilus-cache` and validate with fresh Nautilus replay before claiming edge."
  - fallback → keep the current generic text.
- No change to the `EXPERIMENTAL` banner.

#### 4.6 Tests for UI — explicitly deferred

UI tests are out of scope for Slice B (see §5). The `NautilusPanel` currently has zero tests, and adding a meaningful Vitest setup for it inside the 400-line budget would require creating scaffolding that belongs in a separate slice.

### Out of scope for Slice B

- Any change to `backend_nautilus/backtest/cache.py`, `nautilus_cache.py`, `nautilus_cache_evaluator.py`, `legacy_cache_bridge.py`, or `bar_snapshot_actor.py`.
- Any change to `scripts/run_backtest_nautilus.py` or `scripts/build_cache_nautilus.py` cache flags or behavior.
- New cache modes (e.g. `fresh_with_fallback`, `nautilus_batch`, multi-strategy cache evaluator).
- Cache directory management UI (browse, create, clean, invalidate, build-on-demand).
- Multi-strategy cache orchestration.
- Generator / legacy `backend/` cache migration.
- Indicator math, strategy YAML, fill model, order model, paper/live, L2/depth, Binance execution, or real trading changes.
- New UI tests for `NautilusPanel.jsx` (no Vitest setup exists; defer to a dedicated slice).
- User-facing docs updates (`CLAUDE.md`, `manual/NAUTILUS_*.md`, `docs/NAUTILUS_*.md`).
- Removal of the legacy `use_indicator_cache` API field.
- Renaming or relocating the cache directories.

---

## 5. Affected areas

| Area | Expected impact |
|---|---|
| `backend_nautilus/api/backtest_routes.py` | New `cache_mode` + `cache_dir` fields in `RunBody`; backward-compat shim for `use_indicator_cache`; new validation rule; subprocess command update; run-record persistence of resolved cache mode/dir. |
| `backend_nautilus/tests/test_api_backtest.py` | ~8 new test cases covering cache mode selection, validation, and backward compatibility. |
| `frontend/src/components/nautilus/NautilusPanel.jsx` | Replace single checkbox with three-option selector; add `cacheDir` input; add validation banner; update request body; enrich cache badge and SCREENING banner. |
| `backend_nautilus/api/backtest_routes.py` result endpoint | No schema change (already returns `cache_source` / `cache_stats` / `result_class`); ensure new fields are persisted and exposed for tooling. |

### CANONICAL vs LEGACY impact

- **CANONICAL (`backend_nautilus/`)**: this slice is purely canonical-backend work. It exposes the cache contract that Slice A locked in. It does not modify the cache contract itself.
- **LEGACY (`backend/`)**: no changes. The legacy indicator cache remains a compatibility input for `--use-indicator-cache` / `cache_mode="legacy"`. The legacy cache directory `data/indicator_cache/btcusdt_precise` is not renamed and is not migrated.
- **CLI (`scripts/run_backtest_nautilus.py`)**: no changes. The CLI is already correct; this slice makes the API/UI match it.

---

## 6. Cache mode contract (binding for Slice B)

The three values of `cache_mode` map deterministically to existing CLI behavior. No new cache modes are introduced.

| `cache_mode` | CLI flag(s) | Default cache dir | `cache_source` (result) | `result_class` allowed | Validation |
|---|---|---|---|---|---|
| `none` | none | n/a (fresh replay) | `null` | `VALIDATED` (with native/compat execution) | none beyond existing execution-mode rules |
| `nautilus_native` | `--use-nautilus-cache` (+ optional `--cache-dir`) | `data/nautilus_indicator_cache/btcusdt_precise` | `nautilus_native` | `SCREENING` (hard) | `execution_mode` MUST be `compat_fixed_slippage`. Stale or missing days hard-fail per Slice A contract. |
| `legacy` | `--use-indicator-cache` | `data/indicator_cache/btcusdt_precise` | `legacy_indicator_bridge` | `SCREENING` (hard) | None new. Lenient missing-day filter remains as in Slice A. |

Additional rules:

- `cache_mode` is the single source of truth going forward. `use_indicator_cache` is a deprecated shim.
- Default value of `cache_mode` is `none` (preserves current default behavior).
- A request that sets both `use_indicator_cache=true` and `cache_mode=nautilus_native` is rejected with 400.
- A request that sets `cache_mode=nautilus_native` with `execution_mode != "compat_fixed_slippage"` is rejected with 400.
- `cache_dir` is silently ignored when `cache_mode != "nautilus_native"`. (We do not 400 — the operator may have left a stale value in their client.)
- The resolved `cache_mode` and resolved `cache_dir` are persisted on the run record so the result endpoint can report provenance even if the run is queried from a different client than the one that launched it.

---

## 7. API request/response implications

### Request (`POST /api/nautilus/backtest/run`)

New fields on `RunBody`:

- `cache_mode: Literal["none", "nautilus_native", "legacy"] = "none"`
- `cache_dir: Optional[str] = None`

Retained field:

- `use_indicator_cache: bool = False` (deprecated; resolved server-side)

Response shape (`POST /run`) is unchanged: `{ run_id, status, status_message }`.

### Response (`GET /api/nautilus/backtest/runs/{run_id}/result`)

No schema change. The result endpoint already returns `cache_source`, `cache_stats`, and `result_class`. Slice B makes those values reachable for `cache_source == "nautilus_native"` by exposing the matching request field. Slice B also persists the resolved `cache_mode` and `cache_dir` on the run record so the result object can echo the operator's actual intent for auditability (additive only).

### Error responses (400)

New error cases, all returning HTTP 400 with a structured `detail` of the form `{ message, errors: [...] }` (matches existing pattern):

- `cache_mode="nautilus_native"` + `execution_mode != "compat_fixed_slippage"`.
- `cache_mode="nautilus_native"` + `cache_dir` provided that points to a non-existent directory AND the operator passed a `cache_dir` explicitly (the runtime may still fail at evaluation time; this validation is best-effort, not a hard pre-flight check).
- `use_indicator_cache=True` + `cache_mode != "none" && cache_mode != "legacy"`.

Deprecation header: when `use_indicator_cache=True` is coerced into `cache_mode="legacy"`, the response includes a `Deprecation: true` header and the response body includes a `warnings: ["use_indicator_cache is deprecated, set cache_mode='legacy' or 'none'"]` array.

---

## 8. UI interaction and provenance/result clarity goals

### Interaction goals

1. **One place to choose cache mode.** The operator sees a three-option selector in the ADVANCED section. The current control ("use indicator cache" checkbox) is replaced.
2. **No silent mismatches.** The operator sees a danger banner if they pick `nautilus_native` while `execution_mode` is anything other than `compat_fixed_slippage`. The banner is informational; the API is the source of truth and will reject illegal combinations with a clear error.
3. **Provenance visible at a glance.** The result row shows a single-line cache badge whose text starts with the cache source, followed by coverage (N/N days) and elapsed time. A tooltip exposes the full provenance payload.
4. **SCREENING warning explains the source.** The SCREENING banner text explicitly says whether the result came from `Nautilus-native` (strict, recommended) or `legacy bridge` (lenient, deprecated).
5. **No behavior change for operators who never touched cache.** The default `cache_mode="none"` reproduces the current default. Operators who never open ADVANCED see no diff.

### Provenance/result clarity goals

- An operator who reads the result surface can answer three questions without opening the log file:
  1. **Did this run use a cache at all?** (yes/no, by presence of badge)
  2. **Which cache system?** (`Nautilus-native` / `legacy bridge` / fallback)
  3. **Is the result validation-grade?** (badge + `result_class` + SCREENING banner)
- The `SCREENING` banner and the `cache_source` label together make it impossible to mistake a cache screening number for a fresh-replay validation number.

---

## 9. Acceptance criteria

| ID | Criterion |
|---|---|
| AC1 | `RunBody` exposes `cache_mode: Literal["none", "nautilus_native", "legacy"]` defaulting to `"none"`. |
| AC2 | `RunBody` exposes `cache_dir: Optional[str]`, used only when `cache_mode == "nautilus_native"`. |
| AC3 | `cache_mode="nautilus_native"` adds `--use-nautilus-cache` to the subprocess command, and `--cache-dir <dir>` only when `cache_dir` is provided. |
| AC4 | `cache_mode="legacy"` adds `--use-indicator-cache` to the subprocess command and never adds `--cache-dir`. |
| AC5 | `cache_mode="none"` adds no cache flag to the subprocess command. |
| AC6 | `cache_mode="nautilus_native"` with `execution_mode != "compat_fixed_slippage"` returns HTTP 400 with a structured error. |
| AC7 | `use_indicator_cache=True` with `cache_mode` omitted resolves to `cache_mode="legacy"` and emits a `Deprecation: true` response header and a `warnings` array entry. |
| AC8 | `use_indicator_cache=True` combined with `cache_mode="nautilus_native"` (or any non-legacy value) returns HTTP 400. |
| AC9 | Resolved `cache_mode` and resolved `cache_dir` are persisted on the run record and exposed in the result object. |
| AC10 | API tests cover: default `none`, `nautilus_native` (with and without `cache_dir`), `legacy`, the `nautilus_native` + `execution_mode` 400 case, the `use_indicator_cache` shim case (both directions), and the conflicting-selection 400 case. |
| AC11 | The UI replaces the "use indicator cache" checkbox with a three-option selector whose option text reflects the operational meaning (SCREENING only, deprecated, fresh replay). |
| AC12 | The UI shows a danger banner when `cache_mode == "nautilus_native"` and `execution_mode != "compat_fixed_slippage"`. |
| AC13 | The UI shows a `cacheDir` text input only when `cache_mode == "nautilus_native"`, pre-filled with the canonical default. |
| AC14 | The UI cache badge text starts with the cache source name (`Nautilus-native` / `legacy bridge` / fallback) and includes coverage (N/N days) when available. |
| AC15 | The cache badge has a `title` tooltip that lists `cache_source`, `cache_mode`, `validated_dates`, `missing_dates` (if any), and `elapsed_s`. |
| AC16 | The SCREENING banner text distinguishes `Nautilus-native` from `legacy bridge` provenance. |
| AC17 | The selector and the `cacheDir` input are disabled while a run is in flight. |
| AC18 | No change to `backend_nautilus/backtest/cache.py`, `nautilus_cache.py`, `nautilus_cache_evaluator.py`, `legacy_cache_bridge.py`, `bar_snapshot_actor.py`, `scripts/run_backtest_nautilus.py`, `scripts/build_cache_nautilus.py`, or any file under `backend/`. |
| AC19 | No indicator math, strategy rule, fill model, or order execution semantics change. |
| AC20 | `pytest backend_nautilus/tests/test_api_backtest.py` passes with the new tests and no regressions in existing tests. |

---

## 10. Success criteria

A new operator (or Ramiro) can, in under a minute from the UI:

1. open ADVANCED, see the three cache mode options with their operational meaning, and pick one;
2. know immediately if the chosen cache mode is incompatible with the current execution mode (danger banner, no surprise 400 from the API);
3. run a backtest with the canonical Nautilus-native cache and see a result whose badge and SCREENING banner make the cache source and screening classification unmistakable;
4. run a backtest with `none` and see the same UI surface as before — no regression for operators who never touch cache;
5. inspect a result's cache badge tooltip to confirm `cache_source`, `cache_mode`, `validated_dates`, and `elapsed_s` without opening the log file.

---

## 11. Rollback plan

Slice B is an additive, non-destructive change to the API and UI. Rollback is safe and does not affect cache storage, replay, fills, or persisted run records.

1. Revert `backend_nautilus/api/backtest_routes.py` to its pre-Slice-B version. The legacy `use_indicator_cache` field continues to work as before. New `cache_mode` / `cache_dir` fields stop being read.
2. Revert `backend_nautilus/tests/test_api_backtest.py` additions. Keep the original test cases intact.
3. Revert `frontend/src/components/nautilus/NautilusPanel.jsx` to its pre-Slice-B version. The "use indicator cache" checkbox returns.
4. Optional cleanup: remove the `cache_mode` / `cache_dir` columns from the run record schema if they were added (low cost, may be retained for future slices).

Persisted run records created under Slice B will simply have a `cache_mode` field that the reverted code ignores. No data corruption risk.

---

## 12. Fidelity / false-confidence risk framing

### Fidelity

- **No impact.** Slice B does not touch indicator calculation, replay, signal generation, fill model, order execution, or cache storage/keys. The new API field, validation, and subprocess command update are pure plumbing.
- The `nautilus-native` cache path's strict validation (stale, missing, mixed-provenance hard-fail) is enforced by the same code Slice A locked in. This slice cannot weaken that contract.
- Wall-clock is not used for any decision path; the new fields do not change throttling, timing, or replay boundaries.

### False confidence

This is the **primary risk Slice B exists to reduce**, not introduce. The risk is:

- Operator runs a backtest, sees numbers, assumes validation-grade edge.
- Numbers came from a cache that they did not realize they were using, and that has weaker validation guarantees than they expected.

Slice B reduces that risk on three independent axes:

1. **Explicit selection.** The operator must pick a cache mode. The default is `none` (fresh replay). They cannot get a cache result by accident.
2. **Provenance in the result.** The badge and tooltip make the cache source visible. A legacy bridge result is no longer misread as "the same cache" as a nautilus-native result.
3. **SCREENING warning with source.** The warning banner names the source, so even a hurried operator sees "legacy bridge" (with "deprecated" implication) vs "Nautilus-native" (canonical but still SCREENING).

Risks Slice B could itself introduce if executed sloppily:

- A bug in the new validation rule that allows `nautilus_native` + `execution_mode != "compat_fixed_slippage"` through, which would produce a result that violates Slice A's hard contract. **Mitigation:** explicit unit test (AC10) covering this exact case.
- A UI state desync where the selector says `nautilus_native` but the request body still sends `use_indicator_cache=true` (or vice versa). **Mitigation:** both pieces of state live in the same component and are set/cleared together; the request builder uses a single resolved value.
- Backward-compat coercion that silently overrides a deliberate operator choice. **Mitigation:** coercion only happens when `use_indicator_cache=true` and `cache_mode` is omitted (the legacy default). When both are explicitly set and disagree, the API returns 400.

---

## 13. Review workload forecast

The exploration estimated ~305 changed lines. Reviewing that estimate against the additional API persistence step and the deprecation-header plumbing, the realistic forecast is:

| Area | Estimated changed lines | Notes |
|---|---|---|
| `backend_nautilus/api/backtest_routes.py` | ~55 | `cache_mode` + `cache_dir` fields; validation rule; subprocess command update; `Deprecation` header plumbing; run-record persistence of resolved values. |
| `backend_nautilus/tests/test_api_backtest.py` | ~150 | 8 new test cases (AC10). |
| `frontend/src/components/nautilus/NautilusPanel.jsx` | ~110 | Selector state, `cacheDir` input, danger banner, request body update, badge text + tooltip, SCREENING banner text update. |
| **Total** | **~315** | Within the 400-line review budget. |

Slicing recommendation: keep Slice B as a single PR. If implementation creeps over 400 lines, split into B1 (API + tests) and B2 (UI). Do not split further — the API/UI changes share a single contract and reviewers benefit from seeing them together.

Review complexity:

- **API:** low-medium. Straightforward field addition, validation, and subprocess command update. Pattern is established by existing fields like `execution_mode` and `allow_native_experimental`.
- **API tests:** low. Pattern is established by existing `test_api_backtest.py` cases.
- **UI:** medium. Three-option selector, conditional input, danger banner, badge tooltip, SCREENING banner text. State management is the only non-trivial part, and it mirrors the existing `executionMode` / `plannerMode` pattern.

Estimated review time: 1.25-1.75 hours, matching the exploration forecast.

---

## 14. Likely follow-ups (deferred from Slice B)

1. **UI tests for `NautilusPanel.jsx`.** The component has zero tests today. A meaningful Vitest setup (cache selector, danger banner, badge, SCREENING banner) is a separate slice because it requires scaffolding (`setup.js`, test renderers, fetch mocks). Estimated 200-300 lines of test scaffolding + 100-150 lines of component-specific tests.
2. **User-facing docs.** Update `manual/NAUTILUS_*.md`, `docs/NAUTILUS_*.md`, and `CLAUDE.md` to document the three cache modes, the SCREENING semantics, the cache directory defaults, and the API/UI workflow. Estimated 200-400 lines of doc updates, ideally after the API/UI is reviewed and stable.
3. **Cache directory management UI.** Browse, create, clean, invalidate, and trigger-build from the UI. Likely a new "Cache" tab in the Nautilus panel.
4. **Nautilus-native batch screening.** Multi-strategy cache evaluator (Slice D in the Slice A proposal).
5. **Removal of the legacy `use_indicator_cache` field.** After a deprecation window, the field can be removed cleanly.
6. **Heavy cache parity / 3-day parity gate.** Currently a manual on-demand gate from Slice A. Promote to CI after the contract is stable.

---

## 15. Recommendation

Proceed to `sdd-spec` for Slice B with the assumptions in §3 as binding defaults. If the user/parent answers the proposal question round differently, adjust §4-§9 accordingly and re-confirm the line budget before implementation.

Do not bundle Slice B with docs or UI tests — keep them as separate reviewable slices so each PR stays under the 400-line budget.

Above all, keep cache results labeled `SCREENING` in the UI, distinguish provenance in every surface, and require fresh Nautilus replay for final validation.

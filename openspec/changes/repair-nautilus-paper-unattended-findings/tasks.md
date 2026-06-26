# Tasks: Repair Nautilus Paper Unattended Findings

## Review Workload Forecast
| Field | Value |
|-------|-------|
| Estimated changed lines | 450–700 |
| 400-line budget risk | High |
| Chained PRs recommended | Yes |
| Suggested split | PR 1: runtime/state/session safety; PR 2: strategy exit/entry semantics + API visibility + full verification |
| Delivery strategy | ask-on-risk |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: stacked-to-main
400-line budget risk: High

### Suggested Work Units
| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Runtime state safety | PR 1 | Validate session IDs, atomic writes, OpenPosition serialization/resume; focused tests included |
| 2 | Strategy semantics + visibility | PR 2 | Entry rollback, partial retry, graceful shutdown, HALTED discovery, determinism/fidelity verification |

## Phase 1: RED tests for runtime/state safety
- [x] 1.1 Add failing tests for `run_live_nautilus.py` OpenPosition serialization/resume shape, including SL/TP/trailing/partial fields and no pending-order restore.
- [x] 1.2 Add failing tests for atomic `_save_state` behavior and invalid `session_id` rejection/containment in runtime and supervisor paths.

## Phase 2: GREEN runtime/state safety
- [x] 2.1 Add contained `session_id` validation before per-session write paths in `scripts/run_live_nautilus.py` and `scripts/trading_supervisor.py`.
- [x] 2.2 Add atomic JSON writer and use it for paper state plus practical `gaveup.json` writes.
- [x] 2.3 Serialize final/publisher OpenPosition payload with direction, entry, SL/TP, trailing, partial, remaining_pct; resume management state only.

## Phase 3: RED tests for strategy/supervisor/API behavior
- [x] 3.1 Add failing tests for native entry submit failure/rejection rollback in `backend_nautilus/signals/yaml_signal_strategy.py`.
- [x] 3.2 Add failing tests for partial-exit rejection retrying same reduce-only intent and CRITICAL/gate preservation on exhaustion.
- [x] 3.3 Add failing tests for supervisor graceful Ctrl+C stop-first behavior and API gaveup-only HALTED discovery.

## Phase 4: GREEN strategy/supervisor/API behavior
- [x] 4.1 Make native entry state tentative/rollback-safe around submit failure or rejection without adding wall-clock or backtest/live decision branches.
- [x] 4.2 Replace partial-exit rejection flatten fallback with bounded same-intent reduce-only retry; preserve gate and CRITICAL on exhaustion.
- [x] 4.3 Update supervisor KeyboardInterrupt to write per-session `stop.request`, wait boundedly, then kill survivors.
- [x] 4.4 Update `backend_nautilus/api/live_routes.py` discovery to include `gaveup.json`-only HALTED sessions.

## Phase 5: Verification / refactor
- [x] 5.1 Run targeted backend tests: `test_paper_unattended_ac.py`, `test_paper_per_session_files.py`, `test_trading_supervisor.py`, `test_native_exit_rejection.py`, `test_api_live_sessions.py`.
- [x] 5.2 Run determinism/fidelity checks relevant to shared strategy behavior; confirm no cache mutation/rebuild required.

## Phase 6: Judgment Day (JD) Remediation — CURRENTLY PENDING

### JD Remediation: Non-Finite JSON Sanitization

> **Addendum — 2026-06-25**: The latest Judgment Day review flagged a non-finite JSON warning in `scripts/run_live_nautilus.py`. Python's `json.dumps` with `allow_nan=False` (or default `allow_nan=True` producing `NaN`/`Infinity` tokens that are not valid JSON per RFC 8259) requires sanitization of every computed field that feeds into JSON payloads, not just serialized model/dataclass fields.

**Scope:**
This remediation targets non-finite (`NaN`, `Infinity`, `-Infinity`) values in JSON payloads written by the paper runtime. It MUST sanitize or reject non-finite values in the following payload categories:

| Payload Category | Typical source file(s) | Fields at risk |
|---|---|---|
| Snapshot fields | `scripts/run_live_nautilus.py` (`_build_snapshot`) | `unrealized_pnl`, `equity`, `position` indicators, `heartbeat_ts` (unlikely but defensive) |
| Trade / history / log payloads | `backend_nautilus/live/` recorder, `backend_nautilus/signals/yaml_signal_strategy.py` (`_native_open_trade` ledger) | `realized_pnl`, `fill_price`, `size`, `commission`, `exit_price` |
| Indicators / rolling metrics | `backend_nautilus/registry/`, `backend_nautilus/indicators/` | Any computed indicator value (rolling averages, std deviations, percentiles, ratios) |
| Equity history | `scripts/run_live_nautilus.py` (equity tracking), `backend_nautilus/live/` | `equity`, `drawdown`, `peak_equity` |
| Persisted capital fallback | `scripts/run_live_nautilus.py` (`_save_state`, `_read_crash_recovery_state`) | `capital`, `starting_capital` |

**Implementation approach:**
1. Add a shared sanitizer helper (e.g., `_sanitize_finite(obj) -> obj`) that recursively walks dicts/lists and replaces `NaN`/`Infinity`/`-Infinity` values with `None` (or a sentinel like `"NON_FINITE"` for explicit traceability).
2. Apply it immediately before every `json.dumps` call that writes to disk or publishes a WS snapshot.
3. Use `allow_nan=False` in all `json.dumps` calls as a second defense — the sanitizer must run first so `allow_nan=False` never encounters non-finite values.
4. Log at WARNING level when a non-finite value is sanitized, including the key path (e.g., `"indicators.vwap_weekly"`) so operators can diagnose upstream computation errors.

- [x] 6.1 Implement `_sanitize_finite()` shared sanitizer in `scripts/run_live_nautilus.py` (or a shared utility accessible to both runtime and strategy).
- [x] 6.2 Apply sanitizer to snapshot `_build_snapshot()` JSON payload before `os.replace` write.
- [x] 6.3 Apply sanitizer to `_save_state()` JSON payload.
- [x] 6.4 Confirm trade/history/log coverage stays within `scripts/run_live_nautilus.py` snapshot/state payloads for this fix; `yaml_signal_strategy.py` and live recorder changes are out of scope because the confirmed JD warning targeted runtime snapshots/state only.
- [x] 6.5 Apply sanitizer to equity history tracking writes. (Covered via `_build_snapshot()` sanitization)
- [x] 6.6 Apply sanitizer to persisted capital fallback paths. (`_finite_float_or_default` in `_load_state` / `_read_crash_recovery_state`)
- [x] 6.7 Add focused tests: snapshot field non-finite → sanitized to None; trade field NaN → None; indicator NaN → None; equity Infinity → None; persisted capital NaN → None. (21 tests in `test_paper_per_session_files.py`)
- [x] 6.8 Re-run targeted test suite (all files from Phase 5.1) and confirm no regressions. (146 passed, 1 skipped — clean)
- [x] 6.9 Run fresh Judgment Day after fix to confirm the non-finite JSON warning is resolved. (APPROVED ✅ — Judge A + Judge B, 2026-06-25)

### JD Remediation: STOPPING / gaveup Staleness
- [x] STOPPING remains authoritative even if `stop.request` is removed; live child waits/timeout-kills, exited child becomes STOPPED.
- [x] Resume/snapshot serialization avoids Infinity/non-finite JSON for specific fields already patched (`unrealized_pnl`).
- [x] Stale `gaveup.json` is cleared on successful start; API prefers fresh running snapshot over stale halt state.
- [x] NON-FINITE JSON: comprehensive sanitization across confirmed `scripts/run_live_nautilus.py` JSON payload categories (snapshot, trade/log entries included in snapshots, indicators, equity, persisted capital).

## Next Step
All phases complete (1–6). Judgment Day APPROVED ✅ (Judge A + Judge B, 2026-06-25). Ready for commit/PR boundary — no commits yet.

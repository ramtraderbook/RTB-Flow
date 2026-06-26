# Design: Repair Nautilus Paper Unattended Findings

## Technical Approach
Implement a targeted reliability patch in the existing paper/Nautilus path only. Preserve the shared `YAMLSignalStrategy` path and event-driven strategy decisions; runtime/supervisor code may use wall-clock for process health only. Paper remains `nautilus_trade_fill`/Sandbox. No cache files are touched.

## Architecture Decisions

| Decision | Choice | Alternatives considered | Rationale |
|---|---|---|---|
| Resume state | Serialize/restore full `OpenPosition` management fields, but never restore `_pending_native_exit` or invent exchange order state | Continue flat-restart for Sandbox; synthesize pending exit | Requirements need unattended management continuity; Sandbox cannot persist in-flight orders, so pending order state must remain empty. |
| State persistence | Add one atomic JSON writer used by `_save_state` and snapshot/offline writes | Keep direct `open(..., "w")` for state | Readers must see old-or-new valid JSON. `os.replace` already matches snapshot pattern. |
| Session containment | Centralize bare `session_id` validation and resolved-path containment before creating session write paths | Rely on caller/API validation only | Supervisor and runtime both write paths; each write owner must defend itself. |
| Partial retry | Store enough pending-exit intent to resubmit the same reduce-only partial order; full exits may still use `close_all_positions` | Retry all failures with full flatten | Flattening TP1 changes risk semantics and violates intent preservation. |
| Entry ownership | Treat native entry state as tentative until submit succeeds; rollback `_current_position` and `_pending_native_entry` on failure/rejection | Keep optimistic open state | Prevents false open gates when native submit fails. |

## Data Flow

    snapshot/state.json --read--> _read_crash_recovery_state
           |                         |
           └─ full OpenPosition --> reconcile_resume(management only)
                                      └─ pending exits cleared

    ExitSignal(TP1) --> _submit_native_exit stores pending intent
          rejection/denial --> retry same reduce-only qty/order
          retry ceiling --> CRITICAL, pending gate preserved

## File Changes

| File | Action | Description |
|---|---|---|
| `scripts/run_live_nautilus.py` | Modify | Add session-id validation/containment in `_resolve_session_paths`; add atomic JSON helper; serialize all `OpenPosition` fields in publisher and final `_save_state`; keep pending native exits absent on resume. |
| `scripts/trading_supervisor.py` | Modify | Validate `NodeSpec.session_id`; keep session paths contained; on `KeyboardInterrupt`, write each live node's per-session `stop.request`, wait bounded, then kill only survivors; write `gaveup.json` atomically if practical. |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modify | Move native `_current_position` assignment behind successful submit or rollback on exception/false; make rejection handlers retry partial exits via stored reduce-only intent; CRITICAL after bounded retries with gate preserved. |
| `backend_nautilus/api/live_routes.py` | Modify | Discover session dirs containing `gaveup.json` even without `snapshot.json`; use `gaveup.json` fields as fallback summary data. |
| Tests listed in prompt | Modify/Add | Cover resume schema, atomic writes, containment rejection, graceful shutdown, gaveup-only discovery, partial retry, and entry rollback. |

## Interfaces / Contracts

`position` snapshot/state payload must include: `strategy_name`, `side`/`direction`, `entry_price`, `entry_time_ms`, `initial_sl`, `current_sl`, `tp1_price`, `tp2_price`, `position_size_pct`, `convergence_score`, `trailing_activated`, `highest_price`, `lowest_price`, `tp1_hit`, `remaining_pct`, `size_usdt` when available. Missing legacy fields default as current `reconcile_resume` does.

`_pending_native_exit` for partial exits must include `reason`, `intended_price`, `exit_price`, `intended_time`, `close_pct`, and enough quantity basis to resubmit the same reduce-only partial intent. Rejection handlers must not clear this flag.

## Testing Strategy

| Layer | What to Test | Approach |
|---|---|---|
| Unit | `OpenPosition` serialization/resume; entry rollback; same-intent partial retry | Extend `test_paper_unattended_ac.py` and `test_native_exit_rejection.py` with mocks for submit success/failure. |
| Integration-ish | Session path containment, atomic state save, gaveup-only discovery, graceful supervisor interrupt | Extend per-session, live API, and supervisor tests using `tmp_path` and fake process objects. |
| Regression | Paper fidelity/determinism remains native/Sandbox, no cache mutation | Run focused tests plus existing determinism/fidelity tests relevant to paper runtime. |

## Migration / Rollout

No migration required. Runtime reads legacy snapshots with defaults and writes richer payloads on the next snapshot/state save.

## Open Questions

- None.

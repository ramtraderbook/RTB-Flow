# Proposal: Repair Nautilus Paper Unattended Findings

## Intent
Make Nautilus paper trading reliable for unattended operation over days/weeks by fixing verified runtime, resume, shutdown, visibility, and exit-intent gaps without changing deferred real/testnet policy.

## Scope
### In Scope
- Correct paper session resume state so open-position exit intent survives restart.
- Prevent false "position open" strategy state when native entry submission fails.
- Make paper runtime state writes atomic.
- Validate and contain `session_id` before using it in write paths.
- Prefer graceful supervisor shutdown via per-session stop request before kill fallback.
- Discover HALTED sessions from `gaveup.json` even when `snapshot.json` is missing.
- Replace partial-exit rejection flatten fallback with bounded reduce-only retry and CRITICAL/manual intervention on exhaustion.

### Out of Scope
- Real/testnet feature improvements unless the same shared fix is required and preserves current policy.
- Cache rebuilds or backtest fidelity changes unrelated to these defects.
- Already-fixed HEAD `9310478` items unless tests regress.

## Capabilities
### New Capabilities
- `paper-unattended-reliability`: unattended paper runtime resilience, resume recovery, shutdown, and halted-session visibility.
- `paper-exit-intent-preservation`: bounded retry behavior for rejected/failed partial exits without silent full flatten.

### Modified Capabilities
- `nautilus-paper-runtime`: state persistence, path containment, and supervisor lifecycle behavior.
- `nautilus-yaml-signal-strategy`: entry state ownership must follow accepted/submitted order state, not pre-submit optimism; partial exit rejection must retry the same reduce-only intent rather than silently flatten.

## Approach
Apply a targeted reliability patch set: align serialized open-position schema with `OpenPosition`; make strategy open-state mutation rollback-safe around native submit; replace non-atomic state writes with temp-file replace; locally validate `session_id`; implement graceful Ctrl+C stop request with bounded wait before kill; include `gaveup.json` in HALTED discovery; implement bounded reduce-only partial retry with CRITICAL/manual intervention when exhausted.

## Affected Areas
| Area | Impact | Description |
|------|--------|-------------|
| `scripts/run_live_nautilus.py` | Modified | Resume schema, atomic state writes, session path validation |
| `scripts/trading_supervisor.py` | Modified | Session path validation and graceful shutdown |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modified | Entry state rollback/ownership and partial-exit retry policy |
| `backend_nautilus/api/live_routes.py` | Modified | HALTED discovery from `gaveup.json` |

## Risks
| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Retry loop over-submits exits | Med | Bound retries and require reduce-only same-intent orders |
| Resume compatibility regression | Med | Add tests for old/new snapshot shapes |
| Shutdown delays during Ctrl+C | Low | Bounded wait, then kill fallback |

## Rollback Plan
Revert the targeted patch commit(s). Existing paper behavior returns, including prior hard-kill and flatten fallback semantics. No data migration should be required.

## Success Criteria
- [x] Paper sessions can resume with correct open-position exit state.
- [x] Failed entry submit cannot wedge strategy as "open".
- [x] State files are not left partially written.
- [x] Invalid `session_id` cannot escape session storage.
- [x] Ctrl+C attempts graceful stop before kill.
- [x] HALTED sessions with only `gaveup.json` are visible.
- [x] Rejected TP1 partial exits retry bounded reduce-only intent and surface CRITICAL on exhaustion.
- [ ] JSON state/snapshot payloads reject or sanitize NaN/Infinity (non-finite values) from all payload fields.

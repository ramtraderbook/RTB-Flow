# Delta for Paper Session Control

## MODIFIED Requirements

### Requirement: Orphan Detection on Backend Restart

When the backend restarts and loses `_current_process`, session liveness MUST be
derivable from the snapshot (pid + heartbeat recency). The heartbeat recency
threshold MUST be a single shared constant consistent between
`backend_nautilus/api/live_routes.py` and `scripts/trading_supervisor.py`.
A stale running snapshot MUST NOT permanently block new starts.
(Previously: recency threshold was inconsistent — 6s in live_routes vs 45s in trading_supervisor)

#### Scenario: Stale snapshot after restart

- GIVEN the backend restarted and `_current_process` is null
- AND the snapshot contains a pid with an old heartbeat (beyond the shared recency threshold)
- WHEN a client POSTs `/api/nautilus/live/start`
- THEN the backend treats the session as not-running and allows the start
- OR provides a recovery stop path targeting the pid in the snapshot

#### Scenario: Heartbeat threshold consistency

- GIVEN both `live_routes.py` and `trading_supervisor.py` evaluate heartbeat recency
- WHEN either consumer reads the heartbeat timestamp from a snapshot
- THEN both use the same threshold constant (single source of truth)
- AND no divergence between the two consumers' alive/dead verdict exists

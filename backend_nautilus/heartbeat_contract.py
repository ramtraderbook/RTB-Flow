"""Shared heartbeat staleness constant for Nautilus live components.

Import this in both ``backend_nautilus/api/live_routes.py`` (API freshness check)
and ``scripts/trading_supervisor.py`` (hang detection) to keep heartbeat
staleness detection consistent across consumers.

Single source of truth — prevents divergent 6s vs 45s thresholds that produce
contradictory alive/dead verdicts for the same snapshot.
"""

HEARTBEAT_STALE_S: float = 45.0

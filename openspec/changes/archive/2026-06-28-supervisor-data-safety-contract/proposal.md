# Proposal: Supervisor Data Safety Contract

## Intent

Local symptom patches lacked shared global invariants, perpetuating an infinite
Judgment Day micro-iteration loop. This change establishes a narrow
**Supervisor / Data Safety Reliability Contract** and a bounded P0/P1 scope:
port-8000 ownership, restart + degraded-health policy, UTC downloader windows,
DepthHF single-writer safety, and heartbeat consistency.

## Scope

### In Scope (P0 + essential P1)

- Kline + OI UTC day boundaries (`backend/backtest/data_downloader.py`) — P0
- Untrusted port-8000 escalation path: ERROR log + wait, no silent no-op (P0)
- `_wait_for_backend` MUST require `healthy:true`, not just HTTP 200 (P1)
- No-response recorder debounce: distinguish busy vs dead via bounded backoff (P1)
- DepthHF single-writer enforcement + sidecar visibility, tied to orphan sweep (P1)
- Heartbeat consistency: align 6s vs 45s, or document divergence rationale (P1)
- Doc alignment: `docs/DEPTH_AND_SUPERVISOR.md`, `docs/PLAYWRIGHT_VISUAL_TESTING.md`
- New `docs/SUPERVISOR_DATA_SAFETY_CONTRACT.md` — invariants source of truth
- 7 scenario-level tests (exploration §Recommended Test Strategy, minus frontend-kill)

### Out of Scope

- Frontend port 5173 trust gate (P2, separate change)
- Sidecar auto-merge back into daily Parquet
- Broad supervisor rewrite / Nautilus live architecture changes
- Real-money B5 execution (postponed)
- Speculative warnings beyond the 6 verified knots

## Capabilities

### New Capabilities

- `supervisor-data-safety`: Reliability contract — port-8000 ownership, restart
  policy, recorder control-plane, downloader UTC windows, DepthHF single-writer,
  heartbeat consistency.

### Modified Capabilities

- `paper-session-control`: "Orphan Detection on Backend Restart" recency
  threshold MUST be consistent across consumers (6s vs 45s aligned or documented).

## Approach

Approach B (Formal Contract + Enforcement). Pin invariants in
`docs/SUPERVISOR_DATA_SAFETY_CONTRACT.md` as the single shared reference;
implement per-knot fixes that enforce the referenced invariant; gate each fix
behind a scenario-level test. No supervisor rewrite, no new process model.

LEGACY touched: `backend/`, `scripts/supervisor.py`. CANÓNICO touched:
`backend_nautilus/api/live_routes.py`, `scripts/trading_supervisor.py`. Fidelity
impact is POSITIVE: removes a data-integrity bug (local-TZ day windows) that
corrupts kline/OI inputs feeding the indicator cache and backtests. No wall-clock
leak and no determinism change introduced (no decision-path time source touched).

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `scripts/supervisor.py` | Modified | Trust escalation, healthy check, debounce, orphan sweep, flush-before-kill, confirm-stop |
| `backend/backtest/data_downloader.py` | Modified | UTC day windows (klines + OI) |
| `backend/backtest/data_loader.py` | Modified | Parquet validity check before skip-download |
| `backend/recorder/depth_hf_recorder.py` | Modified | Single-writer enforcement + sidecar visibility |
| `backend_nautilus/api/live_routes.py` | Modified | Heartbeat threshold consistency |
| `scripts/trading_supervisor.py` | Modified | Heartbeat threshold consistency |
| `backend/tests/test_supervisor_reliability.py` | New | 7 scenario-level tests |
| `docs/SUPERVISOR_DATA_SAFETY_CONTRACT.md` | New | Invariants source of truth |
| `docs/DEPTH_AND_SUPERVISOR.md`, `docs/PLAYWRIGHT_VISUAL_TESTING.md` | Modified | Trust-gate docs + absolute `--app-dir` |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Scope creep reopens the micro-iteration loop | Medium | Only verified knots; reject speculative warnings |
| UTC fix invalidates existing kline/OI downloads | Medium | Re-download affected dates; cache warns on code_hash mismatch |
| Heartbeat change alters trading_supervisor restart cadence | Low | Align cadence to publisher (0.5s) or document divergence rationale |
| DepthHF lock contention under stress | Low | Bounded wait + sidecar fallback already in place |

## Rollback Plan

Each knot is an independent additive commit; revert individually. Behavioral
changes may optionally be feature-flagged via `RTB_SUPERVISOR_CONTRACT=on/off`
only if a release-order conflict emerges — otherwise prefer independent reverts.
After any revert touching UTC windows, rebuild kline/OI caches for affected
date ranges.

## Dependencies

- Existing `scripts/supervisor.py`, `backend_nautilus/api/live_routes.py`,
  `scripts/trading_supervisor.py`
- Binance REST API unchanged (UTC-partitioned kline/OI data)
- `pytest` for scenario-level tests

## Success Criteria

- [ ] 7 scenario-level tests pass: UTC boundaries, healthy check, trust-gate
  escalation, cooldown persistence, orphan sweep, sidecar recovery, heartbeat
  consistency
- [ ] No-response debounce distinguishes busy (90s load) from dead (restart)
- [ ] Untrusted port-8000 occupant triggers ERROR; no silent no-op
- [ ] UTC download boundaries match UTC regardless of host local TZ
- [ ] No regression in `pytest backend/tests`
- [ ] Review forecast produced at sdd-tasks; slices sized under the 400-line budget

## Proposal Question Round

Assumptions needing review before spec/design:

1. Heartbeat consistency: a single shared threshold (e.g. 10s) across consumers,
   or two documented divergent thresholds with explicit rationale?
2. Trust escalation: ERROR log + wait sufficient for P0, or add an operator
   notification channel (email/Telegram)?
3. UTC fix: one-shot re-download of already-downloaded klines/OI, or only new
   downloads going forward?
4. DepthHF single-writer: rely on the orphan-sweep window, or introduce an
   explicit file lock (potentially a new dependency)?
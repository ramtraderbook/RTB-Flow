/**
 * FleetPage — multi-bot fleet control dashboard (Paso 11 MVP).
 *
 * Design: docs/MULTIBOT_FLEET_DASHBOARD_DESIGN.md. Reads declared nodes +
 * supervisor-internal state (state, heartbeat, backoff/restart counts) via
 * useFleetState (polls GET /api/nautilus/fleet/state). Start/Stop/Restart
 * buttons POST to /api/nautilus/fleet/nodes/{session_id}/{action}.
 *
 * State machine (scripts/trading_supervisor.py NodeSupervisor):
 *   STARTING -> RUNNING -> (RESTARTING | STOPPING) -> STOPPED
 *   any -> HALTED (crash ceiling reached, gaveup.json)
 *
 * Button gating (respects backend 409 — a start against a non-terminal node
 * is rejected, design D3 stale-start-request time-bomb fix):
 *   Start   — enabled only when state is STOPPED or HALTED
 *   Stop    — enabled only when state is NOT already STOPPED
 *   Restart — always enabled while the supervisor is online (convenience
 *             endpoint; sequences stop-then-start server-side when live,
 *             or is equivalent to Start when already terminal)
 *
 * Style: dark trading theme, semantic status colours matching
 * SessionSelector/FRONTEND_STYLE_GUIDE.md conventions.
 */
import { useCallback, useState } from 'react'
import useFleetState, { type FleetNode } from '../hooks/useFleetState'
import SessionSafetySummary from '../components/nautilus/SessionSafetySummary'

// ── Shared styles (mirrors SessionSelector CARD/LABEL) ──────────────────────

const CARD = {
  background: 'var(--color-panel-alt)',
  borderRadius: 6,
  padding: '12px 14px',
  marginBottom: 8,
}

const LABEL = {
  color: 'var(--color-text-muted)',
  fontSize: 11,
  fontFamily: 'monospace',
  letterSpacing: '0.06em',
} as const

// ── Status badge ──────────────────────────────────────────────────────────────

const STATE_CFG: Record<string, { color: string; glow: string; label: string }> = {
  RUNNING: { color: '#22c55e', glow: '0 0 5px #22c55e', label: 'RUNNING' },
  STARTING: { color: '#3b82f6', glow: '0 0 5px #3b82f6', label: 'STARTING' },
  RESTARTING: { color: '#f59e0b', glow: '0 0 5px #f59e0b', label: 'RESTARTING' },
  STOPPING: { color: '#f59e0b', glow: '0 0 5px #f59e0b', label: 'STOPPING' },
  STOPPED: { color: '#94a3b8', glow: 'none', label: 'STOPPED' },
  HALTED: { color: '#ef4444', glow: '0 0 6px #ef4444', label: 'HALTED' },
}

function stateCfg(state: string | undefined) {
  return STATE_CFG[state ?? ''] ?? { color: '#94a3b8', glow: 'none', label: state ?? 'UNKNOWN' }
}

function StatusDot({ state }: { state: string | undefined }) {
  const cfg = stateCfg(state)
  return (
    <span
      style={{
        display: 'inline-block',
        width: 8,
        height: 8,
        borderRadius: '50%',
        background: cfg.color,
        boxShadow: cfg.glow,
        flexShrink: 0,
      }}
    />
  )
}

function StatusBadge({ state }: { state: string | undefined }) {
  const cfg = stateCfg(state)
  return (
    <span
      style={{
        color: cfg.color,
        fontFamily: 'monospace',
        fontSize: 10,
        fontWeight: 700,
        letterSpacing: '0.08em',
      }}
    >
      {cfg.label}
    </span>
  )
}

// ── Numeric / age helpers ────────────────────────────────────────────────────

// Consumes the same unit the backend emits for heartbeat_ts: SECONDS since
// epoch (NodeSupervisor._get_heartbeat_ts() / to_fleet_dict()). ageSeconds is
// the caller-computed delta (now_seconds - heartbeat_ts), NOT milliseconds.
function fmtAge(ageSeconds: number | null | undefined): string {
  if (!Number.isFinite(ageSeconds as number)) return '—'
  const val = ageSeconds as number
  // A meaningfully-negative age means heartbeat_ts is in the FUTURE (backend↔
  // browser clock skew). Surface it instead of silently showing a fresh '<1s'
  // forever (a large skew would otherwise mask a stale/dead node as healthy).
  if (val < -2) return 'skew?'
  if (val < 1) return '<1s'
  if (val < 60) return `${Math.floor(val)}s`
  return `${Math.floor(val / 60)}m`
}

// FIX 2 (Sonnet WARNING): surface backoff/next-restart visibility for
// HALTED/RESTARTING nodes — otherwise the operator has no idea when (or with
// what backoff index) a node will retry.
function backoffInfo(node: FleetNode): string {
  if (node.state === 'RESTARTING' && typeof node.restart_due_at === 'number') {
    const secs = node.restart_due_at - Date.now() / 1000
    return `retry ${secs > 0 ? Math.ceil(secs) + 's' : 'now'}`
  }
  if (node.state === 'HALTED' && typeof node.backoff_index === 'number') {
    return `backoff #${node.backoff_index}`
  }
  return '—'
}

// ── Action button ─────────────────────────────────────────────────────────────

const BTN_BASE = {
  fontFamily: 'monospace',
  fontSize: 10,
  fontWeight: 700,
  letterSpacing: '0.05em',
  padding: '3px 8px',
  borderRadius: 4,
  cursor: 'pointer',
  border: '1px solid transparent',
  background: 'transparent',
} as const

function ActionButton({
  label,
  color,
  disabled,
  pending,
  onClick,
}: {
  label: string
  color: string
  disabled: boolean
  pending: boolean
  onClick: () => void
}) {
  return (
    <button
      type="button"
      disabled={disabled || pending}
      onClick={onClick}
      aria-label={label}
      style={{
        ...BTN_BASE,
        color: disabled ? 'var(--color-text-muted)' : color,
        borderColor: disabled ? 'var(--color-border)' : `${color}55`,
        opacity: pending ? 0.5 : 1,
        cursor: disabled || pending ? 'not-allowed' : 'pointer',
      }}
    >
      {pending ? '...' : label}
    </button>
  )
}

// ── Row feedback message ─────────────────────────────────────────────────────

function feedbackFor(result: { ok: boolean; httpStatus: number; detail?: string } | null | undefined) {
  if (!result) return null
  if (result.ok) {
    if (result.httpStatus === 202) {
      return { color: '#f59e0b', text: result.detail ?? 'timeout — retry' }
    }
    return { color: '#22c55e', text: 'ok' }
  }
  if (result.httpStatus === 409) {
    return { color: '#f59e0b', text: 'not in a startable state' }
  }
  if (result.httpStatus === 503) {
    // 503 has two distinct meanings from the backend: supervisor offline, OR
    // (start endpoint only) "start would be discarded by stop-wins — retry"
    // while the supervisor IS online. Surface the backend's own detail text
    // instead of a hardcoded string so the operator sees the correct
    // actionable message either way.
    return { color: '#ef4444', text: result.detail ?? 'supervisor offline' }
  }
  if (result.httpStatus === 404) {
    return { color: '#ef4444', text: 'not declared' }
  }
  return { color: '#ef4444', text: result.detail ?? `error ${result.httpStatus}` }
}

// ── Node row ──────────────────────────────────────────────────────────────────

function FleetNodeRow({
  node,
  onStart,
  onStop,
  onRestart,
  actionEntry,
  observedAt,
}: {
  node: FleetNode
  onStart: (id: string) => void
  onStop: (id: string) => void
  onRestart: (id: string) => void
  actionEntry: { pending: boolean; lastResult: any } | undefined
  observedAt: number | null
}) {
  const state = node.state
  const isTerminal = state === 'STOPPED' || state === 'HALTED'
  const canStart = isTerminal
  const canStop = state !== 'STOPPED'
  const pending = !!actionEntry?.pending
  const feedback = feedbackFor(actionEntry?.lastResult)

  return (
    <div
      data-testid="fleet-node-row"
      data-session-id={node.session_id}
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: 4,
        padding: '8px 10px',
        borderRadius: 4,
        border: '1px solid var(--color-border)',
        marginBottom: 6,
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
        <StatusDot state={state} />

        <span
          style={{
            fontFamily: 'monospace',
            fontSize: 12,
            color: 'var(--color-text)',
            flex: '1 1 auto',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            whiteSpace: 'nowrap',
          }}
          title={node.session_id}
        >
          {node.strategy ?? node.name ?? node.session_id}
        </span>

        <span style={{ fontFamily: 'monospace', fontSize: 10, color: 'var(--color-text-muted)', minWidth: 90, textAlign: 'right' }}>
          {node.session_id}
        </span>

        <span style={{ minWidth: 74, textAlign: 'right' }}>
          <StatusBadge state={state} />
        </span>

        <span style={{ fontFamily: 'monospace', fontSize: 11, color: 'var(--color-text-secondary)', minWidth: 40, textAlign: 'right' }}>
          {typeof node.restarts_in_window === 'number' ? node.restarts_in_window : '—'}
        </span>

        <span data-testid="fleet-age-cell" style={{ fontFamily: 'monospace', fontSize: 11, color: 'var(--color-text-muted)', minWidth: 44, textAlign: 'right' }}>
          {fmtAge(node.heartbeat_ts != null && observedAt != null ? observedAt - node.heartbeat_ts : null)}
        </span>

        <span style={{ fontFamily: 'monospace', fontSize: 10, color: 'var(--color-text-muted)', minWidth: 70, textAlign: 'right' }}>
          {backoffInfo(node)}
        </span>

        <div style={{ display: 'flex', gap: 6, minWidth: 190, justifyContent: 'flex-end', alignItems: 'center' }}>
          {feedback && (
            <span style={{ fontFamily: 'monospace', fontSize: 9, color: feedback.color, marginRight: 4 }}>
              {feedback.text}
            </span>
          )}
          <ActionButton
            label="START"
            color="#22c55e"
            disabled={!canStart}
            pending={pending}
            onClick={() => onStart(node.session_id)}
          />
          <ActionButton
            label="STOP"
            color="#ef4444"
            disabled={!canStop}
            pending={pending}
            onClick={() => onStop(node.session_id)}
          />
          <ActionButton
            label="RESTART"
            color="#f59e0b"
            disabled={false}
            pending={pending}
            onClick={() => onRestart(node.session_id)}
          />
        </div>
      </div>

      <SessionSafetySummary fields={node} />
    </div>
  )
}

// ── FleetPage ─────────────────────────────────────────────────────────────────

export default function FleetPage() {
  const { nodes, status, isLoading, error, startNode, stopNode, restartNode, actionState, observedAt } = useFleetState()
  const [mountedAt] = useState(() => Date.now() / 1000)
  const ageObservedAt = observedAt ?? mountedAt
  // Retained status describes the last successful poll, not current reachability.
  const supervisorOnline = !isLoading && !error && status === 'online'
  const supervisorUnknown = !isLoading && !!error
  const supervisorLabel = isLoading
    ? 'CHECKING SUPERVISOR'
    : supervisorUnknown
      ? 'SUPERVISOR UNKNOWN'
      : supervisorOnline ? 'SUPERVISOR ONLINE' : 'SUPERVISOR OFFLINE'

  const handleStart = useCallback((id: string) => { startNode(id) }, [startNode])
  const handleStop = useCallback((id: string) => { stopNode(id) }, [stopNode])
  const handleRestart = useCallback((id: string) => { restartNode(id) }, [restartNode])

  return (
    <div style={{ height: '100%', overflowY: 'auto', padding: '12px 14px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10 }}>
        <span style={{ fontFamily: 'monospace', fontSize: 13, fontWeight: 700, color: 'var(--color-text)', letterSpacing: '0.05em' }}>
          FLEET CONTROL
        </span>
        <span
          style={{
            fontFamily: 'monospace',
            fontSize: 10,
            fontWeight: 700,
            padding: '2px 6px',
            borderRadius: 4,
            color: supervisorUnknown ? '#f59e0b' : supervisorOnline ? '#22c55e' : '#94a3b8',
            border: `1px solid ${supervisorUnknown ? '#f59e0b55' : supervisorOnline ? '#22c55e55' : '#37415155'}`,
          }}
        >
          {supervisorLabel}
        </span>
      </div>

      {isLoading && (
        <div className="border border-border text-fg-muted" style={{ ...CARD, fontFamily: 'monospace', fontSize: 12 }}>
          Loading fleet state...
        </div>
      )}

      {/* FIX 4 (Fable, cheap): a transient poll error no longer hides the
          last-known table — useFleetState keeps `nodes` populated on error,
          so show that stale data with an error banner instead of blanking
          the whole page on every hiccup. The table-hiding empty-table-only
          error card below only fires when there is no last-known data. */}
      {!isLoading && error && (
        <div style={{ ...CARD, fontFamily: 'monospace', fontSize: 12, color: '#ef4444', border: '1px solid #ef444455' }}>
          Error polling fleet state: {error}
          {nodes.length > 0 ? ' — showing last known state' : ''}
        </div>
      )}

      {!isLoading && !error && status === 'offline' && (
        <div className="border border-border text-fg-muted" style={{ ...CARD, fontFamily: 'monospace', fontSize: 12 }}>
          Fleet supervisor is not running or not publishing state. Start{' '}
          <code>scripts/trading_supervisor.py</code> (with <code>--hold</code> to allow
          restarts after all nodes go terminal) to enable fleet control.
        </div>
      )}

      {!isLoading && !error && status === 'online' && nodes.length === 0 && (
        <div className="border border-border text-fg-muted" style={{ ...CARD, fontFamily: 'monospace', fontSize: 12 }}>
          Supervisor is online but no nodes are declared.
        </div>
      )}

      {!isLoading && nodes.length > 0 && (
        <div className="border border-border" style={CARD}>
          <div
            className="border-b border-border"
            style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '0 10px 6px', marginBottom: 6 }}
          >
            <span style={{ ...LABEL, flex: '1 1 auto', marginLeft: 20 }}>STRATEGY</span>
            <span style={{ ...LABEL, minWidth: 90, textAlign: 'right' }}>SESSION</span>
            <span style={{ ...LABEL, minWidth: 74, textAlign: 'right' }}>STATE</span>
            <span style={{ ...LABEL, minWidth: 40, textAlign: 'right' }}>RST</span>
            <span style={{ ...LABEL, minWidth: 44, textAlign: 'right' }}>AGE</span>
            <span style={{ ...LABEL, minWidth: 70, textAlign: 'right' }}>BACKOFF</span>
            <span style={{ ...LABEL, minWidth: 190, textAlign: 'right' }}>ACTIONS</span>
          </div>

          {nodes.map((node) => (
            <FleetNodeRow
              key={node.session_id}
              node={node}
              onStart={handleStart}
              onStop={handleStop}
              onRestart={handleRestart}
              actionEntry={actionState[node.session_id]}
              observedAt={ageObservedAt}
            />
          ))}
        </div>
      )}
    </div>
  )
}

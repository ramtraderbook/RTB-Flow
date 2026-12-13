/**
 * ExecutionGatePanel — read-only ExecutionGate status panel.
 *
 * Sourced from GET /api/nautilus/live/gate-status via useExecutionGate.
 * Renders enabled/dry_run/caps/kill-switch-tripped state. Contains NO
 * control that mutates gate state (mutation only happens via CLI arming or
 * the flatten-all action, per ui-operator-contract).
 *
 * Honesty guard (JD FE3): when the hook's latest poll failed, or the
 * freshness gate reports `{"status":"unavailable"}`, this panel must NOT
 * render the last known-good enabled/kill-switch values with full
 * confidence — it renders a visibly STALE/UNAVAILABLE state instead (reduced
 * opacity + explicit indicator, per FRONTEND_STYLE_GUIDE.md).
 *
 * Props:
 *   sessionId?: string | null — threads the active session into the poll.
 */
import useExecutionGate from '../../hooks/useExecutionGate'

const CARD = {
  background: 'var(--color-panel-alt)',
  border: '1px solid var(--color-border)',
  borderRadius: 6,
  padding: '12px 14px',
}

const LABEL = { color: 'var(--color-text-muted)', fontSize: 11, fontFamily: 'monospace', letterSpacing: '0.06em' }
const VALUE = { color: 'var(--color-fg)', fontSize: 13, fontFamily: 'monospace', fontWeight: 600 }

function fmt(v: any) {
  if (v === null || v === undefined) return '—'
  return String(v)
}

interface ExecutionGatePanelProps {
  sessionId?: string | null
}

export default function ExecutionGatePanel({ sessionId = null }: ExecutionGatePanelProps) {
  const { gateStatus, isStale } = useExecutionGate(sessionId)

  const enabled = gateStatus?.enabled
  const dryRun = gateStatus?.dry_run
  // Kill switch is considered tripped when the gate is disabled AND the
  // backend explicitly reports a trip flag (avoids false positives before
  // any session has ever armed the gate).
  const killSwitchTripped = enabled === false && Boolean(gateStatus?.kill_switch_tripped)

  return (
    <div style={{ ...CARD, marginBottom: 8, opacity: isStale ? 0.5 : 1 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
        <div style={LABEL}>EXECUTION GATE</div>
        {isStale && (
          <span
            role="status"
            style={{
              color: '#f59e0b',
              fontFamily: 'monospace',
              fontSize: 10,
              fontWeight: 700,
              letterSpacing: '0.06em',
            }}
          >
            STALE / UNAVAILABLE
          </span>
        )}
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px 24px' }}>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>ENABLED</div>
          <div style={{ ...VALUE, color: enabled ? '#22c55e' : '#f43f5e' }}>
            {enabled === undefined ? '—' : String(enabled)}
          </div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>DRY RUN</div>
          <div style={{ ...VALUE, color: dryRun ? '#f59e0b' : '#94a3b8' }}>
            {dryRun === undefined ? '—' : String(dryRun)}
          </div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>MAX POSITION (USDT)</div>
          <div style={VALUE}>{fmt(gateStatus?.max_position_usdt)}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>MAX DAILY LOSS (USDT)</div>
          <div style={VALUE}>{fmt(gateStatus?.max_daily_loss_usdt)}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>MAX LEVERAGE</div>
          <div style={VALUE}>{fmt(gateStatus?.max_leverage)}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>ALLOWED SYMBOLS</div>
          <div style={VALUE}>
            {Array.isArray(gateStatus?.allowed_symbols) ? gateStatus.allowed_symbols.join(', ') : '—'}
          </div>
        </div>
      </div>

      {killSwitchTripped && (
        <div
          role="status"
          style={{
            marginTop: 10,
            padding: '6px 10px',
            borderRadius: 4,
            background: '#450a0a',
            border: '1px solid #7f1d1d',
            color: '#f87171',
            fontFamily: 'monospace',
            fontSize: 11,
            fontWeight: 700,
            letterSpacing: '0.04em',
          }}
        >
          KILL SWITCH TRIPPED
        </div>
      )}
    </div>
  )
}

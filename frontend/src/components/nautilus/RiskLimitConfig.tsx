/**
 * RiskLimitConfig — read-only display of ExecutionGate risk caps for the
 * currently RUNNING session's mode.
 *
 * Per design ("Arm is read-only for mainnet"): caps are ALWAYS rendered as
 * read-only text here regardless of mode — this component never edits the
 * gate. paper/testnet cap editing (if ever added) belongs to a separate,
 * explicitly-mutating surface; this panel is display-only across all modes,
 * matching the "no mutating controls" scenario in ui-operator-contract.
 *
 * Honesty guard (JD FE4): `mode` here MUST come from the running session's
 * actual mode (the per-session snapshot's `state.mode`, or a gate-status
 * field carrying the same), never from the operator's local ModeSelector
 * dropdown — otherwise selecting REAL in the dropdown while a testnet
 * session is running would mislabel testnet caps as "RISK LIMITS (REAL)".
 * The caller (NautilusLivePanel) is responsible for passing the running
 * session's mode.
 *
 * Props:
 *   mode: CockpitMode — the RUNNING session's mode (not the local selector).
 *   sessionId?: string | null — threads the active session into the poll.
 */
import useExecutionGate from '../../hooks/useExecutionGate'
import type { CockpitMode } from './ModeSelector'

const CARD = {
  background: 'var(--color-panel-alt)',
  border: '1px solid var(--color-border)',
  borderRadius: 6,
  padding: '12px 14px',
}

const LABEL = { color: 'var(--color-text-muted)', fontSize: 11, fontFamily: 'monospace', letterSpacing: '0.06em' }
const VALUE = { color: 'var(--color-fg)', fontSize: 13, fontFamily: 'monospace', fontWeight: 600 }

interface RiskLimitConfigProps {
  mode?: CockpitMode
  sessionId?: string | null
}

export default function RiskLimitConfig({ mode = 'paper', sessionId = null }: RiskLimitConfigProps) {
  const { gateStatus } = useExecutionGate(sessionId)

  return (
    <div style={{ ...CARD, marginBottom: 8 }}>
      <div style={{ ...LABEL, marginBottom: 8 }}>
        RISK LIMITS ({mode.toUpperCase()}) — read-only
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px 24px' }}>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>MAX POSITION (USDT)</div>
          <div style={VALUE}>{gateStatus?.max_position_usdt ?? '—'}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>MAX DAILY LOSS (USDT)</div>
          <div style={VALUE}>{gateStatus?.max_daily_loss_usdt ?? '—'}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>MAX LEVERAGE</div>
          <div style={VALUE}>{gateStatus?.max_leverage ?? '—'}</div>
        </div>
      </div>
      <div style={{ ...LABEL, fontSize: 10, marginTop: 8, color: 'var(--color-text-muted)' }}>
        Caps are configured via MAINNET_*/TESTNET_* env vars and armed CLI-only;
        no control here mutates the gate.
      </div>
    </div>
  )
}

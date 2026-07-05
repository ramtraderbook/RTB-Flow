/**
 * RiskLimitConfig — read-only display of ExecutionGate risk caps for the
 * currently selected mode.
 *
 * Per design ("Arm is read-only for mainnet"): caps are ALWAYS rendered as
 * read-only text here regardless of mode — this component never edits the
 * gate. paper/testnet cap editing (if ever added) belongs to a separate,
 * explicitly-mutating surface; this panel is display-only across all modes,
 * matching the "no mutating controls" scenario in ui-operator-contract.
 *
 * Props:
 *   mode: 'paper' | 'testnet' | 'real'
 */
import useExecutionGate from '../../hooks/useExecutionGate'

const CARD = {
  background: '#0d1320',
  border: '1px solid var(--color-border)',
  borderRadius: 6,
  padding: '12px 14px',
}

const LABEL = { color: '#64748b', fontSize: 11, fontFamily: 'monospace', letterSpacing: '0.06em' }
const VALUE = { color: 'var(--color-fg)', fontSize: 13, fontFamily: 'monospace', fontWeight: 600 }

interface RiskLimitConfigProps {
  mode?: 'paper' | 'testnet' | 'real'
}

export default function RiskLimitConfig({ mode = 'paper' }: RiskLimitConfigProps) {
  const { gateStatus } = useExecutionGate()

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
      <div style={{ ...LABEL, fontSize: 10, marginTop: 8, color: '#475569' }}>
        Caps are configured via MAINNET_*/TESTNET_* env vars and armed CLI-only;
        no control here mutates the gate.
      </div>
    </div>
  )
}

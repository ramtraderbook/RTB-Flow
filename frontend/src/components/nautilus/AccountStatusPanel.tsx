/**
 * AccountStatusPanel — read-only account/balance/connection status panel.
 *
 * Sourced from GET /api/nautilus/live/account-status via useAccountStatus.
 * Contains NO control that mutates state.
 *
 * Honesty guard (JD FE3): when the hook's latest poll failed, or the
 * freshness gate reports `{"status":"unavailable"}`, this panel must NOT
 * render the last known-good balance/connected values with full confidence
 * — it renders a visibly STALE/UNAVAILABLE state instead (reduced opacity +
 * explicit indicator, per FRONTEND_STYLE_GUIDE.md).
 *
 * Props:
 *   sessionId?: string | null — threads the active session into the poll.
 */
import useAccountStatus from '../../hooks/useAccountStatus'
import { formatUSD } from '../../utils/format'

const CARD = {
  background: '#0d1320',
  border: '1px solid var(--color-border)',
  borderRadius: 6,
  padding: '12px 14px',
}

const LABEL = { color: '#64748b', fontSize: 11, fontFamily: 'monospace', letterSpacing: '0.06em' }
const VALUE = { color: 'var(--color-fg)', fontSize: 13, fontFamily: 'monospace', fontWeight: 600 }

interface AccountStatusPanelProps {
  sessionId?: string | null
}

export default function AccountStatusPanel({ sessionId = null }: AccountStatusPanelProps) {
  const { accountStatus, isStale } = useAccountStatus(sessionId)

  const balance = accountStatus?.balance
  const equity = accountStatus?.equity
  const connected = accountStatus?.connected

  return (
    <div style={{ ...CARD, marginBottom: 8, opacity: isStale ? 0.5 : 1 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
        <div style={LABEL}>ACCOUNT STATUS</div>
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
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px 24px', alignItems: 'center' }}>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>BALANCE</div>
          <div style={VALUE}>{balance === undefined || balance === null ? '—' : formatUSD(balance)}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>EQUITY</div>
          <div style={VALUE}>{equity === undefined || equity === null ? '—' : formatUSD(equity)}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>CONNECTION</div>
          <div style={{ ...VALUE, color: connected ? '#22c55e' : '#f43f5e' }}>
            {connected === undefined ? '—' : (connected ? 'CONNECTED' : 'DISCONNECTED')}
          </div>
        </div>
      </div>
    </div>
  )
}

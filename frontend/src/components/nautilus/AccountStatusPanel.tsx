/**
 * AccountStatusPanel — read-only account/balance/connection status panel.
 *
 * Sourced from GET /api/nautilus/live/account-status via useAccountStatus.
 * Contains NO control that mutates state.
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

export default function AccountStatusPanel() {
  const { accountStatus } = useAccountStatus()

  const balance = accountStatus?.balance
  const equity = accountStatus?.equity
  const connected = accountStatus?.connected

  return (
    <div style={{ ...CARD, marginBottom: 8 }}>
      <div style={{ ...LABEL, marginBottom: 8 }}>ACCOUNT STATUS</div>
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

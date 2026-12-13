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
 * Honesty guard (paso8-real-cockpit-ui #1): balance/equity are NOT the same
 * kind of number depending on `source`:
 *   - "venue"           — confirmed real balance read from the exchange.
 *   - "internal_ledger" — a paper/fallback figure, NOT a confirmed venue
 *                         balance. Must be visually DISTINCT (never identical
 *                         styling) from a venue-confirmed figure.
 * Also, the backend's own `data_stale` flag (data still flowing but stale,
 * e.g. mid-WS-reconnect while the node keeps running) is a SEPARATE honesty
 * signal from this hook's poll-failure `isStale` — CONNECTED must only ever
 * render when `connected===true AND data_stale!==true`.
 *
 * Props:
 *   sessionId?: string | null — threads the active session into the poll.
 */
import useAccountStatus from '../../hooks/useAccountStatus'
import { formatUSD } from '../../utils/format'

const CARD = {
  background: 'var(--color-panel-alt)',
  border: '1px solid var(--color-border)',
  borderRadius: 6,
  padding: '12px 14px',
}

const LABEL = { color: 'var(--color-text-muted)', fontSize: 11, fontFamily: 'monospace', letterSpacing: '0.06em' }
const VALUE = { color: 'var(--color-fg)', fontSize: 13, fontFamily: 'monospace', fontWeight: 600 }

function fmtAgo(ts: number | null | undefined): string {
  if (!ts) return '—'
  const deltaS = Math.max(0, Math.floor((Date.now() - ts) / 1000))
  if (deltaS < 60) return `${deltaS}s ago`
  const m = Math.floor(deltaS / 60)
  if (m < 60) return `${m}m ago`
  const h = Math.floor(m / 60)
  return `${h}h ago`
}

interface AccountStatusPanelProps {
  sessionId?: string | null
}

export default function AccountStatusPanel({ sessionId = null }: AccountStatusPanelProps) {
  const { accountStatus, isStale } = useAccountStatus(sessionId)

  const balance = accountStatus?.balance
  const equity = accountStatus?.equity
  const backendConnected = accountStatus?.connected === true
  const dataStale = accountStatus?.data_stale === true
  const source = accountStatus?.source // 'venue' | 'internal_ledger' | undefined

  // Real connection honesty: only CONNECTED when the backend reports BOTH
  // connected AND fresh data. A running node with stale data (e.g. mid-WS
  // reconnect) must show a degraded state, never a confident green CONNECTED.
  //
  // W3: `isStale` is the HOOK-level poll-failure/last-good signal — SEPARATE
  // from the backend's own `data_stale` field. When the hook itself couldn't
  // refresh (poll failure), the value in `accountStatus` may be an arbitrarily
  // old last-good snapshot; rendering a confident green "CONNECTED" from it
  // would be a false-confidence regression even though `data_stale` (a
  // backend-reported field baked into that stale snapshot) says otherwise.
  const connectionLabel =
    isStale
      ? 'STALE / NO DATA'
      : accountStatus?.connected === undefined
        ? '—'
        : backendConnected && !dataStale
          ? 'CONNECTED'
          : backendConnected && dataStale
            ? 'STALE (DEGRADED)'
            : 'DISCONNECTED'
  const connectionColor =
    isStale
      ? '#f59e0b'
      : backendConnected && !dataStale ? '#22c55e' : backendConnected && dataStale ? '#f59e0b' : '#f43f5e'

  // T2: an absent/unknown `source` must never render as a bare, unlabeled
  // number that could be mistaken for a confirmed venue balance — always
  // surface a muted "UNKNOWN SOURCE" badge in that case.
  const sourceLabel = source === 'venue' ? 'VENUE' : source === 'internal_ledger' ? 'INTERNAL LEDGER' : 'UNKNOWN SOURCE'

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
          <div style={{ ...LABEL, fontSize: 10, display: 'flex', alignItems: 'center', gap: 6 }}>
            <span>BALANCE</span>
            <span
              style={{
                padding: '1px 6px',
                borderRadius: 3,
                fontSize: 9,
                fontWeight: 700,
                letterSpacing: '0.05em',
                background: source === 'venue' ? '#052e1b' : source === 'internal_ledger' ? '#422006' : 'var(--color-surface-2)',
                color: source === 'venue' ? '#4ade80' : source === 'internal_ledger' ? '#f59e0b' : '#94a3b8',
                border: `1px solid ${source === 'venue' ? '#14532d' : source === 'internal_ledger' ? '#78350f' : '#334155'}`,
              }}
            >
              {sourceLabel}
            </span>
          </div>
          <div style={VALUE}>{balance === undefined || balance === null ? '—' : formatUSD(balance)}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>EQUITY</div>
          <div style={VALUE}>{equity === undefined || equity === null ? '—' : formatUSD(equity)}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>CONNECTION</div>
          <div style={{ ...VALUE, color: connectionColor }}>{connectionLabel}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>LAST DATA</div>
          <div style={VALUE}>{fmtAgo(accountStatus?.last_data_ts)}</div>
        </div>
      </div>
    </div>
  )
}

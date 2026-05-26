/**
 * NautilusLivePanel — Main live engine monitoring panel.
 *
 * Sub-components:
 *   StatusBar        — LIVE/OFFLINE badge + metadata
 *   PositionCard     — current position or FLAT
 *   EquityCard       — equity curve (reuses EquityCurveChart)
 *   IndicatorsGrid   — key registry values
 *   RecentTradesTable — last 10 closed trades
 */
import { useMemo } from 'react'
import useNautilusLive from '../../hooks/useNautilusLive'
import EquityCurveChart from '../generator/EquityCurveChart'
import { formatNumber, formatUSD, formatPercent2 } from '../../utils/format'

// ── Shared styles ──────────────────────────────────────────────────────────────

const CARD = {
  background: '#0d1320',
  border: '1px solid #1e293b',
  borderRadius: 6,
  padding: '12px 14px',
}

const LABEL = { color: '#64748b', fontSize: 11, fontFamily: 'monospace', letterSpacing: '0.06em' }
const VALUE = { color: '#e2e8f0', fontSize: 13, fontFamily: 'monospace', fontWeight: 600 }

function fmtUptime(s) {
  if (!s && s !== 0) return '—'
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = Math.floor(s % 60)
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`
  if (m > 0) return `${m}m ${String(sec).padStart(2, '0')}s`
  return `${sec}s`
}

function fmtTs(ms) {
  if (!ms) return '—'
  return new Intl.DateTimeFormat('es-AR', {
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }).format(new Date(ms))
}

function pnlColor(val) {
  if (val === null || val === undefined || isNaN(val)) return '#94a3b8'
  return val >= 0 ? '#22c55e' : '#f43f5e'
}

// ── StatusBar ──────────────────────────────────────────────────────────────────

function StatusBar({ state, isConnected }) {
  if (!isConnected) {
    return (
      <div style={{ ...CARD, display: 'flex', alignItems: 'center', gap: 10, marginBottom: 12 }}>
        <div style={{ width: 10, height: 10, borderRadius: '50%', background: '#475569' }} />
        <span style={{ color: '#475569', fontFamily: 'monospace', fontSize: 12, letterSpacing: '0.1em' }}>
          CONNECTING...
        </span>
      </div>
    )
  }

  if (!state || state.status === 'offline') {
    return (
      <div style={{ ...CARD, display: 'flex', alignItems: 'center', gap: 10, marginBottom: 12, borderColor: '#374151' }}>
        <div style={{ width: 10, height: 10, borderRadius: '50%', background: '#ef4444' }} />
        <span style={{ color: '#ef4444', fontFamily: 'monospace', fontSize: 12, letterSpacing: '0.1em', fontWeight: 700 }}>
          ENGINE OFFLINE
        </span>
        <span style={{ color: '#475569', fontFamily: 'monospace', fontSize: 11, marginLeft: 8 }}>
          Run: scripts/run_live_nautilus.py --strategy &lt;name&gt;
        </span>
      </div>
    )
  }

  const mode = state.mode === 'testnet' ? 'TESTNET' : 'MAINNET'
  const modeColor = state.mode === 'testnet' ? '#f59e0b' : '#22c55e'

  return (
    <div style={{ ...CARD, display: 'flex', alignItems: 'center', gap: 14, marginBottom: 12, flexWrap: 'wrap' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <div style={{
          width: 10, height: 10, borderRadius: '50%', background: '#22c55e',
          boxShadow: '0 0 6px #22c55e',
        }} />
        <span style={{ color: '#22c55e', fontFamily: 'monospace', fontSize: 12, letterSpacing: '0.1em', fontWeight: 700 }}>
          LIVE
        </span>
      </div>
      <span style={{ color: '#94a3b8', fontFamily: 'monospace', fontSize: 11 }}>
        strategy: <span style={{ color: '#e2e8f0', fontWeight: 600 }}>{state.strategy}</span>
      </span>
      <span style={{ color: modeColor, fontFamily: 'monospace', fontSize: 11, fontWeight: 600 }}>{mode}</span>
      <span style={{ color: '#475569', fontFamily: 'monospace', fontSize: 11 }}>
        uptime: <span style={{ color: '#94a3b8' }}>{fmtUptime(state.uptime_s)}</span>
      </span>
      <span style={{ color: '#475569', fontFamily: 'monospace', fontSize: 11 }}>
        last hb: <span style={{ color: '#94a3b8' }}>{fmtTs(state.heartbeat_ts)}</span>
      </span>
    </div>
  )
}

// ── PositionCard ───────────────────────────────────────────────────────────────

function PositionCard({ state }) {
  const pos = state?.position

  if (!pos) {
    return (
      <div style={{ ...CARD, marginBottom: 12 }}>
        <div style={{ ...LABEL, marginBottom: 6 }}>POSITION</div>
        <div style={{ color: '#64748b', fontFamily: 'monospace', fontSize: 16, fontWeight: 700, letterSpacing: '0.1em' }}>
          FLAT
        </div>
      </div>
    )
  }

  const sideColor = pos.side?.toUpperCase() === 'LONG' ? '#22c55e' : '#f43f5e'

  return (
    <div style={{ ...CARD, marginBottom: 12 }}>
      <div style={{ ...LABEL, marginBottom: 8 }}>POSITION</div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px 24px', alignItems: 'flex-start' }}>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>SIDE</div>
          <div style={{ color: sideColor, fontFamily: 'monospace', fontSize: 16, fontWeight: 700 }}>
            {pos.side?.toUpperCase() ?? '—'}
          </div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>ENTRY</div>
          <div style={VALUE}>{formatNumber(pos.entry_price, 2)}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>SIZE (USDT)</div>
          <div style={VALUE}>{formatNumber(pos.size_usdt, 2)}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>UNREAL. PnL</div>
          <div style={{ ...VALUE, color: pnlColor(pos.unrealized_pnl) }}>
            {pos.unrealized_pnl >= 0 ? '+' : ''}{formatNumber(pos.unrealized_pnl, 2)} USDT
          </div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>OPEN SINCE</div>
          <div style={VALUE}>{fmtTs(pos.entry_time_ms)}</div>
        </div>
      </div>
    </div>
  )
}

// ── EquityCard ─────────────────────────────────────────────────────────────────

function EquityCard({ state }) {
  const curve = useMemo(() => state?.equity_history ?? [], [state])
  const capital = state?.capital ?? null
  const pnlPct = state?.pnl_pct ?? null

  return (
    <div style={{ ...CARD, marginBottom: 12 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
        <div style={LABEL}>EQUITY</div>
        <div style={{ display: 'flex', gap: 16, alignItems: 'center' }}>
          {capital !== null && (
            <span style={{ ...VALUE, fontSize: 15 }}>{formatUSD(capital)}</span>
          )}
          {pnlPct !== null && (
            <span style={{ fontFamily: 'monospace', fontSize: 13, fontWeight: 600, color: pnlColor(pnlPct) }}>
              {pnlPct >= 0 ? '+' : ''}{formatNumber(pnlPct, 2)}%
            </span>
          )}
        </div>
      </div>
      <EquityCurveChart curve={curve} />
    </div>
  )
}

// ── IndicatorsGrid ─────────────────────────────────────────────────────────────

const INDICATOR_LABELS = {
  ohlcv_close: 'Price',
  ohlcv_high: 'High',
  ohlcv_low: 'Low',
  vwap_session: 'VWAP Session',
  vwap_session_tap: 'VWAP Tap',
  vwap_weekly: 'VWAP Weekly',
  cvd_5m: 'CVD 5m',
  cvd_15m: 'CVD 15m',
  cvd_4h: 'CVD 4h',
  delta_net_5m: 'Delta 5m',
  delta_net_15m: 'Delta 15m',
  rsi_5m: 'RSI 5m',
  rsi_4h: 'RSI 4h',
  atr_5m: 'ATR 5m',
  vah_4h: 'VAH 4h',
  val_4h: 'VAL 4h',
  vpoc_4h: 'VPOC 4h',
  footprint_vpoc_4h: 'FP VPOC 4h',
  oi_current: 'OI',
  oi_trend_4h: 'OI Trend 4h',
}

function fmtIndicator(key, val) {
  if (val === null || val === undefined) return '—'
  // String values (trends, etc.)
  if (typeof val === 'string') return val
  const n = parseFloat(val)
  if (isNaN(n)) return String(val)
  if (key.startsWith('rsi')) return formatNumber(n, 1)
  if (key.startsWith('atr')) return formatNumber(n, 2)
  if (key.startsWith('cvd') || key.startsWith('delta')) {
    return (n >= 0 ? '+' : '') + formatNumber(n, 2)
  }
  if (key === 'oi_current') return formatNumber(n / 1e6, 2) + 'M'
  return formatNumber(n, 2)
}

function indicatorColor(key, val) {
  if (val === null || val === undefined || typeof val === 'string') return '#e2e8f0'
  const n = parseFloat(val)
  if (isNaN(n)) return '#e2e8f0'
  if (key.startsWith('cvd') || key.startsWith('delta')) return n >= 0 ? '#22c55e' : '#f43f5e'
  if (key.startsWith('rsi')) {
    if (n >= 70) return '#f43f5e'
    if (n <= 30) return '#22c55e'
  }
  return '#e2e8f0'
}

function IndicatorsGrid({ state }) {
  const indicators = state?.indicators ?? {}
  const keys = Object.keys(INDICATOR_LABELS)

  return (
    <div style={{ ...CARD, marginBottom: 12 }}>
      <div style={{ ...LABEL, marginBottom: 10 }}>INDICATORS</div>
      <div style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fill, minmax(160px, 1fr))',
        gap: '8px 16px',
      }}>
        {keys.map((key) => {
          const raw = indicators[key]
          const display = fmtIndicator(key, raw)
          const color = indicatorColor(key, raw)
          return (
            <div key={key} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '3px 0', borderBottom: '1px solid #0f172a' }}>
              <span style={{ ...LABEL, fontSize: 10 }}>{INDICATOR_LABELS[key]}</span>
              <span style={{ fontFamily: 'monospace', fontSize: 12, fontWeight: 600, color }}>{display}</span>
            </div>
          )
        })}
      </div>
    </div>
  )
}

// ── RecentTradesTable ──────────────────────────────────────────────────────────

function RecentTradesTable({ state }) {
  const trades = useMemo(() => {
    const raw = state?.recent_trades ?? []
    return [...raw].reverse()  // show newest first
  }, [state])

  return (
    <div style={CARD}>
      <div style={{ ...LABEL, marginBottom: 10 }}>RECENT TRADES ({trades.length})</div>
      {trades.length === 0 ? (
        <div style={{ color: '#475569', fontFamily: 'monospace', fontSize: 11 }}>No trades yet</div>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontFamily: 'monospace', fontSize: 11 }}>
            <thead>
              <tr style={{ borderBottom: '1px solid #1e293b' }}>
                {['SIDE', 'ENTRY', 'EXIT', 'SIZE', 'PnL (USDT)', 'PnL%', 'REASON', 'CLOSE'].map((h) => (
                  <th key={h} style={{ ...LABEL, fontSize: 10, padding: '2px 6px', textAlign: 'left', fontWeight: 400 }}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {trades.map((t, i) => {
                const side = t.side?.toUpperCase() ?? '—'
                const sideColor = side === 'LONG' ? '#22c55e' : '#f43f5e'
                const pnl = t.pnl_usdt ?? 0
                return (
                  <tr key={i} style={{ borderBottom: '1px solid #0f172a' }}>
                    <td style={{ padding: '4px 6px', color: sideColor, fontWeight: 700 }}>{side}</td>
                    <td style={{ padding: '4px 6px', color: '#94a3b8' }}>{formatNumber(t.entry_price, 2)}</td>
                    <td style={{ padding: '4px 6px', color: '#94a3b8' }}>{formatNumber(t.exit_price, 2)}</td>
                    <td style={{ padding: '4px 6px', color: '#94a3b8' }}>{formatNumber(t.size_usdt, 2)}</td>
                    <td style={{ padding: '4px 6px', color: pnlColor(pnl), fontWeight: 600 }}>
                      {pnl >= 0 ? '+' : ''}{formatNumber(pnl, 2)}
                    </td>
                    <td style={{ padding: '4px 6px', color: pnlColor(t.pnl_pct) }}>
                      {formatPercent2(t.pnl_pct)}
                    </td>
                    <td style={{ padding: '4px 6px', color: '#64748b', fontSize: 10 }}>
                      {t.exit_reason ?? '—'}
                    </td>
                    <td style={{ padding: '4px 6px', color: '#475569', fontSize: 10 }}>
                      {fmtTs(t.exit_time_ms)}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

// ── NautilusLivePanel ──────────────────────────────────────────────────────────

export default function NautilusLivePanel() {
  const { state, isConnected } = useNautilusLive()
  const isRunning = isConnected && state && state.status === 'running'

  return (
    <div style={{ padding: '12px 16px', maxWidth: 1200, margin: '0 auto' }}>
      <StatusBar state={state} isConnected={isConnected} />

      {isRunning ? (
        <>
          <PositionCard state={state} />

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12, marginBottom: 12 }}>
            <EquityCard state={state} />
            <IndicatorsGrid state={state} />
          </div>

          <RecentTradesTable state={state} />
        </>
      ) : (
        <div style={{
          ...CARD,
          display: 'flex', alignItems: 'center', justifyContent: 'center',
          height: 200, color: '#475569', fontFamily: 'monospace', fontSize: 13,
        }}>
          {isConnected ? 'Waiting for engine data...' : 'Connecting to backend...'}
        </div>
      )}
    </div>
  )
}

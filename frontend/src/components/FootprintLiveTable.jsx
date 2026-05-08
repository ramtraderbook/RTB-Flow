import { useEffect, useState } from 'react'
import useStore from '../hooks/useStore'
import { TF_ROLE_COLORS, tfColor } from '../utils/colors'
import { formatNumber } from '../utils/format'

const C = {
  green: '#22c55e',
  red: '#ef4444',
  yellow: '#f59e0b',
  teal: '#14b8a6',
  blue: '#38bdf8',
  muted: '#475569',
  text: '#cbd5e1',
  label: '#94a3b8',
  dimLabel: '#64748b',
  border: '#1e293b',
  borderDark: '#0f172a',
  bgPanel: '#111827',
}

const HEARTBEAT_STALE_TIMEOUT = 60000
const MARKET_DATA_STALE_TIMEOUT = 90000

const FOOTPRINT_TFS = [
  { key: '1h', label: '1H', role: 'Intradía-L' },
  { key: '4h', label: '4H', role: 'Contexto/IA' },
  { key: '1D', label: '1D', role: 'Macro/IA' },
]

const GRID_COLUMNS = '58px repeat(3, minmax(0, 1fr))'

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '—'
  const total = Math.max(0, Math.round(seconds))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`
  if (m > 0) return `${m}m ${String(s).padStart(2, '0')}s`
  return `${s}s`
}

function fmt(val, decimals = 2) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return '—'
  return formatNumber(Number(val), decimals)
}

function fmtCompact(val, decimals = 1) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return '—'
  const num = Number(val)
  const abs = Math.abs(num)
  if (abs >= 1000) return `${formatNumber(num / 1000, decimals)}K`
  return formatNumber(num, decimals)
}

function fmtPrice(val) {
  return fmt(val, 0)
}

function fmtSigned(val, decimals = 2) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return '—'
  const num = Number(val)
  const sign = num > 0 ? '+' : num < 0 ? '−' : ''
  return `${sign}${formatNumber(Math.abs(num), decimals)}`
}

function fmtPct(val, decimals = 2) {
  const formatted = fmtSigned(val, decimals)
  return formatted === '—' ? '—' : `${formatted}%`
}

function fmtPlainPct(val, decimals = 1) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return '—'
  return `${formatNumber(Number(val), decimals)}%`
}

function fmtRatio(val) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return '—'
  return formatNumber(Number(val), 2)
}

function fundingLabel(direction) {
  if (direction === 'long_pays') return 'Long paga'
  if (direction === 'short_pays') return 'Short paga'
  return 'Neutral'
}

function pressureLabel(value) {
  if (value === 'BID_HEAVY') return 'BID pesado'
  if (value === 'ASK_HEAVY') return 'ASK pesado'
  if (value === 'BALANCED') return 'Balanceado'
  return '—'
}

function pressureColor(value) {
  if (value === 'BID_HEAVY') return C.green
  if (value === 'ASK_HEAVY') return C.red
  return C.dimLabel
}

function obRatioColor(ratio) {
  if (ratio === null || ratio === undefined || !Number.isFinite(Number(ratio))) return C.dimLabel
  const num = Number(ratio)
  if (num > 1) return C.green
  if (num < 1) return C.red
  return C.dimLabel
}

function whaleDominantColor(dominant) {
  if (dominant === 'BUY') return C.green
  if (dominant === 'SELL') return C.red
  return C.dimLabel
}

function whaleRegimeLabel(regime) {
  if (regime === 'EXTREME') return 'EXTREMO'
  if (regime === 'HIGH') return 'ALTO'
  if (regime === 'ABOVE_AVG') return 'SOBRE AVG'
  if (regime === 'NORMAL') return 'NORMAL'
  if (regime === 'LOW') return 'BAJO'
  return '—'
}

function toneSigned(val) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return C.muted
  const num = Number(val)
  if (num > 0) return C.green
  if (num < 0) return C.red
  return C.dimLabel
}

export default function FootprintLiveTable() {
  const connected = useStore((s) => s.connected)
  const connectedAt = useStore((s) => s.connectedAt)
  const lastHeartbeatAt = useStore((s) => s.lastHeartbeatAt)
  const lastMarketDataAt = useStore((s) => s.lastMarketDataAt)
  const indicators = useStore((s) => s.indicators)
  const oi = useStore((s) => s.oi)
  const orderflow = indicators?.orderflow || {}
  const general = indicators?.general || {}
  const depth = indicators?.depth || {}
  const [nowTs, setNowTs] = useState(() => Date.now())

  useEffect(() => {
    const timer = setInterval(() => setNowTs(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])

  const wsAgeRef = lastHeartbeatAt || connectedAt
  const wsAgeMs = connected && wsAgeRef ? nowTs - wsAgeRef : Number.POSITIVE_INFINITY
  const feedAgeRef = lastMarketDataAt || connectedAt
  const feedAgeMs = connected && feedAgeRef ? nowTs - feedAgeRef : Number.POSITIVE_INFINITY
  const isWsFresh = connected && wsAgeMs <= HEARTBEAT_STALE_TIMEOUT
  const isFeedFresh = connected && feedAgeMs <= MARKET_DATA_STALE_TIMEOUT

  let freshnessLabel = 'LIVE'
  if (!connected) freshnessLabel = 'DISCONNECTED'
  else if (!isWsFresh) freshnessLabel = 'HEARTBEAT STALE'
  else if (!isFeedFresh) freshnessLabel = 'STALE FEED'

  const freshnessTone = !connected || !isFeedFresh ? C.red : (isWsFresh ? C.green : C.yellow)

  const rows = FOOTPRINT_TFS.map(({ key, label, role }) => {
    const totalBuy = orderflow[`footprint_live_total_buy_${key}`]
    const totalSell = orderflow[`footprint_live_total_sell_${key}`]
    const totalVol = orderflow[`footprint_live_total_vol_${key}`]

    // Fuente canónica: Volume Profile usa indicators.general.vpoc_{tf}.
    // 1h no existe en VolumeProfileCalculator; solo ahí usamos el VPOC live del footprint.
    const canonicalVpoc = general[`vpoc_${key}`]
    const liveFootprintVpoc = orderflow[`footprint_live_vpoc_${key}`]
    const vpoc = canonicalVpoc ?? liveFootprintVpoc

    // Fuente canónica para resumen por TF: última barra cerrada.
    // delta_current_{tf} es parcial/live y puede repetirse entre 1H/4H/1D.
    const delta = orderflow[`delta_${key}`]
    const cvd = orderflow[`cvd_${key}`]

    const oiChange = key === '1h'
      ? oi.change_1h_pct
      : key === '4h'
        ? oi.change_4h_pct
        : oi.change_day_pct

    return {
      key,
      label,
      role,
      totalVol,
      askVol: totalBuy,
      bidVol: totalSell,
      vpoc,
      delta,
      cvd,
      oiChange,
    }
  })

  const byTf = Object.fromEntries(rows.map((row) => [row.key, row]))
  const whale5m = orderflow['aggressive_percentile_5m'] || null
  const metricRows = [
    { label: 'Vol', color: C.text, value: (row) => fmtCompact(row.totalVol) },
    { label: 'ASK', color: C.green, value: (row) => fmtCompact(row.askVol) },
    { label: 'BID', color: C.red, value: (row) => fmtCompact(row.bidVol) },
    { label: 'VPOC', color: C.yellow, value: (row) => fmtPrice(row.vpoc) },
    { label: 'Delta', color: (row) => toneSigned(row.delta), value: (row) => fmtSigned(row.delta, 1) },
    { label: 'CVD', color: (row) => toneSigned(row.cvd), value: (row) => fmtSigned(Math.abs(row.cvd) >= 1000 ? row.cvd / 1000 : row.cvd, 1) + (Math.abs(Number(row.cvd || 0)) >= 1000 ? 'K' : '') },
    { label: 'OI Δ', color: (row) => toneSigned(row.oiChange), value: (row) => fmtPct(row.oiChange, 2) },
  ]

  const globalRows = [
    {
      label: 'Funding',
      color: Number(general['funding_rate_current'] || 0) >= 0 ? C.green : C.red,
      value: `${fmtSigned(general['funding_rate_current'], 4)}% · ${fundingLabel(general['funding_direction'])}`,
    },
    {
      label: 'VWAP Sesión',
      color: general['vwap_session_position'] === 'ABOVE' ? C.green : general['vwap_session_position'] === 'BELOW' ? C.red : C.yellow,
      value: `${fmtPrice(general['vwap_session'])} · ${general['vwap_session_position'] || '—'} · ${fmtPct(general['price_vs_vwap_session_pct'], 2)}`,
    },
    {
      label: 'OI Percentil',
      color: C.yellow,
      value: `24H ${fmtPlainPct(oi.percentile_24h, 0)} · 7D ${fmtPlainPct(oi.percentile_week, 0)}`,
    },
    {
      label: 'OB Pressure',
      color: pressureColor(depth['ob_depth_pressure']),
      value: pressureLabel(depth['ob_depth_pressure']),
    },
    {
      label: 'OB 5%',
      color: obRatioColor(depth['ob_depth_ratio_5pct']),
      value: fmtRatio(depth['ob_depth_ratio_5pct']),
    },
    {
      label: 'OB 10%',
      color: obRatioColor(depth['ob_depth_ratio_10pct']),
      value: fmtRatio(depth['ob_depth_ratio_10pct']),
    },
    {
      label: 'Net Long',
      color: C.green,
      value: fmtPlainPct(general['net_long_pct'], 1),
    },
    {
      label: 'Net Short',
      color: C.red,
      value: fmtPlainPct(general['net_short_pct'], 1),
    },
    {
      label: 'Whale 5m',
      color: whaleDominantColor(whale5m?.dominant),
      value: whale5m ? `${fmtPlainPct(whale5m.total_whale_pct, 0)} · ${whale5m.dominant || 'NEUTRO'} · ${whaleRegimeLabel(whale5m.regime)}` : '—',
    },
  ]

  return (
    <div className="rounded" style={{ backgroundColor: C.bgPanel, border: `1px solid ${C.border}`, height: '100%', width: '100%', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <div style={{ minHeight: '100%', display: 'flex', flexDirection: 'column' }}>
        <div className="px-4 py-2 flex items-center justify-between" style={{ borderBottom: `1px solid ${C.border}` }}>
          <div className="flex items-center gap-2">
            <div className="w-1 h-4 rounded" style={{ backgroundColor: C.yellow }} />
            <div>
              <div className="text-sm font-semibold tracking-widest" style={{ color: C.label }}>ORDER FLOW SNAPSHOT</div>
              <div className="text-[9px] uppercase tracking-widest" style={{ color: C.muted }}>Footprint + contexto</div>
            </div>
          </div>
          <div className="text-right text-[10px] font-mono">
            <div style={{ color: freshnessTone, fontWeight: 700 }}>{freshnessLabel}</div>
            <div style={{ color: C.dimLabel }}>HB {formatDuration(wsAgeMs / 1000)} · Feed {formatDuration(feedAgeMs / 1000)}</div>
          </div>
        </div>

        <div className="grid px-3 py-1 font-semibold" style={{ gridTemplateColumns: GRID_COLUMNS, borderBottom: `1px solid ${C.border}`, color: C.muted, fontSize: '9px', letterSpacing: '0.05em' }}>
          <span>Métrica</span>
          {FOOTPRINT_TFS.map(({ key, label, role }) => (
            <span key={key} className="text-right" style={{ color: TF_ROLE_COLORS[role]?.text || tfColor(key) }}>{label}</span>
          ))}
        </div>

        <div style={{ flex: 1 }}>
          {metricRows.map((metric, i) => {
            const rowBg = i % 2 === 1 ? 'rgba(30,41,59,0.3)' : 'transparent'
            return (
              <div key={metric.label} className="grid px-3 py-1.5 items-center font-mono" style={{ gridTemplateColumns: GRID_COLUMNS, backgroundColor: rowBg, borderBottom: `1px solid ${C.borderDark}` }}>
                <span style={{ color: typeof metric.color === 'function' ? C.label : metric.color, fontWeight: 700, fontSize: '10px' }}>{metric.label}</span>
                {FOOTPRINT_TFS.map(({ key }) => {
                  const tfRow = byTf[key]
                  const color = typeof metric.color === 'function' ? metric.color(tfRow) : metric.color
                  return (
                    <span key={key} className="text-right" style={{ color, fontWeight: 600, fontSize: '10px' }}>
                      {metric.value(tfRow)}
                    </span>
                  )
                })}
              </div>
            )
          })}

          <div
            className="px-3 py-1.5 flex items-center justify-between"
            style={{
              borderTop: `1px solid ${C.border}`,
              borderBottom: `1px solid ${C.border}`,
              backgroundColor: 'rgba(56,189,248,0.06)',
            }}
          >
            <span className="text-[9px] uppercase tracking-widest font-semibold" style={{ color: C.blue }}>
              Contexto global
            </span>
            <span className="text-[8px] uppercase tracking-widest" style={{ color: C.muted }}>
              No depende de TF
            </span>
          </div>

          <div className="grid grid-cols-2" style={{ borderBottom: `1px solid ${C.borderDark}` }}>
            {globalRows.map((row, i) => (
              <div
                key={row.label}
                className="px-3 py-1.5 font-mono"
                style={{
                  borderRight: i % 2 === 0 ? `1px solid ${C.borderDark}` : 'none',
                  borderBottom: i < globalRows.length - 2 ? `1px solid ${C.borderDark}` : 'none',
                  backgroundColor: i % 3 === 0 ? 'rgba(30,41,59,0.22)' : 'transparent',
                }}
              >
                <div className="text-[9px] uppercase tracking-widest" style={{ color: C.muted }}>{row.label}</div>
                <div className="mt-0.5 truncate" style={{ color: row.color, fontWeight: 700, fontSize: '10px' }} title={row.value}>
                  {row.value}
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}

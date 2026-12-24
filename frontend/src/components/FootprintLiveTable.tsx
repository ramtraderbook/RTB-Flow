import { useEffect, useState } from 'react'
import type { CSSProperties } from 'react'
import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { TF_ROLE_COLORS, tfColor } from '../utils/colors'
import { formatNumber } from '../utils/format'
import { pickByPrefix } from '../utils/selectors'
import { INCOMPLETE_BOOK_TOOLTIP } from '../utils/obDepth'

const C = {
  green: '#22c55e',
  red: '#ef4444',
  yellow: '#f59e0b',
  teal: '#14b8a6',
  blue: '#38bdf8',
  muted: 'var(--color-text-muted)',
  text: 'var(--color-text)',
  label: 'var(--color-text-secondary)',
  dimLabel: 'var(--color-text-secondary)',
  border: 'var(--color-border)',
  borderDark: 'var(--color-border-row)',
}

const HEARTBEAT_STALE_TIMEOUT = 60000
const MARKET_DATA_STALE_TIMEOUT = 90000

const FOOTPRINT_TFS = [
  { key: '1h', label: '1H', role: 'Intradía-L' },
  { key: '4h', label: '4H', role: 'Contexto/IA' },
  { key: '1D', label: '1D', role: 'Macro/IA' },
]

// Lee de orderflow: footprint_live_total_buy/sell_{tf}, footprint_live_vpoc_{tf},
// delta_{tf}, cvd_{tf}, aggressive_percentile_5m/1h. Prefijos cubren 100%.
const FOOTPRINT_ORDERFLOW_PREFIXES = ['footprint_live_', 'delta_', 'cvd_', 'aggressive_percentile_']

// Lee de general: volume_{tf}, vpoc_{tf/1D/1W/1M}, funding_rate_current,
// funding_direction, vwap_session/weekly/monthly(+_position), vah_1D/1W/1M,
// val_1D/1W/1M, net_long_pct, net_short_pct, net_ls_ratio. Prefijos cubren 100%.
const FOOTPRINT_GENERAL_PREFIXES = ['volume_', 'vpoc_', 'funding_', 'vwap_', 'vah_', 'val_', 'net_']

// Lee de depth: ob_depth_pressure, ob_depth_ratio_2pct/5pct/10pct. Prefijo cubre 100%.
const FOOTPRINT_DEPTH_PREFIXES = ['ob_depth_']

const GRID_COLUMNS = '58px repeat(3, minmax(0, 1fr))'
const SHARP_TEXT: CSSProperties = {
  WebkitFontSmoothing: 'antialiased',
  MozOsxFontSmoothing: 'grayscale',
  textRendering: 'geometricPrecision',
}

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

function fmtPercentile(val) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return '—'
  return `P${formatNumber(Number(val), 0)}`
}

function fmtRatio(val) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return '—'
  return formatNumber(Number(val), 2)
}

function clampPct(val) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return 0
  return Math.min(100, Math.max(0, Number(val)))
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
  return '#94a3b8'
}

function obRatioColor(ratio) {
  if (ratio === null || ratio === undefined || !Number.isFinite(Number(ratio))) return C.dimLabel
  const num = Number(ratio)
  if (num > 1) return C.green
  if (num < 1) return C.red
  return 'var(--color-neutral)' 
}

function whaleDominantColor(dominant) {
  if (dominant === 'BUY') return C.green
  if (dominant === 'SELL') return C.red
  return 'var(--color-neutral)' 
}

function whaleRegimeLabel(regime) {
  if (regime === 'EXTREME') return 'EXTREMO'
  if (regime === 'HIGH') return 'ALTO'
  if (regime === 'ABOVE_AVG') return 'SOBRE AVG'
  if (regime === 'NORMAL') return 'NORMAL'
  if (regime === 'LOW') return 'BAJO'
  return '—'
}

function hasWhalePct(stats) {
  return stats?.total_whale_pct !== null && stats?.total_whale_pct !== undefined && Number.isFinite(Number(stats.total_whale_pct))
}

function vwapColor(position) {
  if (position === 'ABOVE') return C.green
  if (position === 'BELOW') return C.red
  return C.yellow
}

function vwapItem(label, price, position) {
  return {
    label,
    color: vwapColor(position),
    value: `${fmtPrice(price)} · ${position || '—'}`,
  }
}

function obItem(label, ratio) {
  const value = fmtRatio(ratio)
  return {
    label,
    color: obRatioColor(ratio),
    value,
    tooltip: ratio == null ? INCOMPLETE_BOOK_TOOLTIP : value,
  }
}

function volumeProfileItem(label, tf) {
  return {
    label,
    levels: [
      { label: 'VAH', color: C.green, value: fmtPrice(tf.vah) },
      { label: 'VPOC', color: C.yellow, value: fmtPrice(tf.vpoc) },
      { label: 'VAL', color: C.red, value: fmtPrice(tf.val) },
    ],
  }
}

function toneSigned(val) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return C.muted
  const num = Number(val)
  if (num > 0) return C.green
  if (num < 0) return C.red
  return 'var(--color-neutral)'
}

export default function FootprintLiveTable() {
  const nodeStale = useStore((s) => s.indicatorSource?.mode === 'node' && !s.indicatorSource.fresh)
  const connected = useStore((s) => s.connected)
  const connectedAt = useStore((s) => s.connectedAt)
  const lastHeartbeatAt = useStore((s) => s.lastHeartbeatAt)
  const lastMarketDataAt = useStore((s) => s.lastMarketDataAt)
  const orderflow = useStore(useShallow((s) => pickByPrefix(s.indicators?.orderflow || {}, FOOTPRINT_ORDERFLOW_PREFIXES)))
  const general = useStore(useShallow((s) => pickByPrefix(s.indicators?.general || {}, FOOTPRINT_GENERAL_PREFIXES)))
  const depth = useStore(useShallow((s) => pickByPrefix(s.indicators?.depth || {}, FOOTPRINT_DEPTH_PREFIXES)))
  const oi = useStore((s) => s.oi)
  // Tick cada 1s para que el contador de edad HB/Feed avance en tiempo real.
  // Es el propósito del timer: un re-render/seg de este único componente es
  // barato y necesario para que la pre-alarma de 0-60s sea visible.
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
    const totalVol = general[`volume_${key}`]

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
  const whale1h = orderflow['aggressive_percentile_1h'] || null
  const whaleSummary = (stats) => hasWhalePct(stats)
    ? `${fmtPercentile(stats.total_whale_pct)} · ${stats.dominant || 'NEUTRO'} · ${whaleRegimeLabel(stats.regime)}`
    : 'Sin datos'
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
      label: 'OI Percentil',
      color: C.yellow,
      value: `24H ${fmtPlainPct(oi.percentile_24h, 0)} · 7D ${fmtPlainPct(oi.percentile_week, 0)}`,
    },
    {
      label: 'VWAP',
      span: 2,
      accent: C.teal,
      items: [
        vwapItem('Sesión', general['vwap_session'], general['vwap_session_position']),
        vwapItem('Semanal', general['vwap_weekly'], general['vwap_weekly_position']),
        vwapItem('Mensual', general['vwap_monthly'], general['vwap_monthly_position']),
      ],
    },
    {
      label: 'Volume Profile',
      span: 2,
      accent: C.yellow,
      items: [
        volumeProfileItem('Diario', { vah: general['vah_1D'], vpoc: general['vpoc_1D'], val: general['val_1D'] }),
        volumeProfileItem('Semanal', { vah: general['vah_1W'], vpoc: general['vpoc_1W'], val: general['val_1W'] }),
        volumeProfileItem('Mensual', { vah: general['vah_1M'], vpoc: general['vpoc_1M'], val: general['val_1M'] }),
      ],
    },
    {
      label: 'OrderBook',
      span: 2,
      accent: pressureColor(depth['ob_depth_pressure']),
      badge: pressureLabel(depth['ob_depth_pressure']),
      badgeColor: pressureColor(depth['ob_depth_pressure']),
      badgeTitle: depth['ob_depth_pressure'] == null ? INCOMPLETE_BOOK_TOOLTIP : undefined,
      items: [
        obItem('Ratio 2%', depth['ob_depth_ratio_2pct']),
        obItem('Ratio 5%', depth['ob_depth_ratio_5pct']),
        obItem('Ratio 10%', depth['ob_depth_ratio_10pct']),
      ],
    },
    {
      label: 'Top Traders L/S',
      span: 2,
      accent: C.blue,
      type: 'longShortBar',
      longPct: general['net_long_pct'],
      shortPct: general['net_short_pct'],
      ratio: general['net_ls_ratio'],
    },
    {
      label: 'Whale Percentiles',
      span: 2,
      accent: C.yellow,
      type: 'whalePair',
      items: [
        { label: 'Percentil 5m', stats: whale5m },
        { label: 'Percentil 1h', stats: whale1h },
      ],
    },
  ]

  return (
    <div className="rounded bg-panel border border-border" style={{ ...SHARP_TEXT, height: '100%', width: '100%', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <div style={{ minHeight: '100%', display: 'flex', flexDirection: 'column' }}>
        <div className="px-4 py-2 flex items-center justify-between border-b border-border">
          <div className="flex items-center gap-2">
            <div className="w-1 h-4 rounded" style={{ backgroundColor: C.yellow }} />
            <div>
              <div className="text-sm font-bold tracking-widest" style={{ color: 'var(--color-text)' }}>ORDER FLOW SNAPSHOT</div>
              <div className="text-[9px] uppercase tracking-wider text-fg-dim">Footprint + contexto</div>
            </div>
          </div>
          <div className="text-right text-[10px] font-mono" style={{ ...SHARP_TEXT }}>
            <div style={{ color: freshnessTone, fontWeight: 700 }}>{freshnessLabel}</div>
            <div style={{ color: C.dimLabel }}>HB {formatDuration(wsAgeMs / 1000)} · Feed {formatDuration(feedAgeMs / 1000)}</div>
          </div>
        </div>

        <div className="grid px-3 py-1 font-bold border-b border-border text-fg-dim" style={{ gridTemplateColumns: GRID_COLUMNS, fontSize: '9.5px', letterSpacing: '0.035em' }}>
          <span>Métrica</span>
          {FOOTPRINT_TFS.map(({ key, label, role }) => (
            <span key={key} className="text-right" style={{ color: TF_ROLE_COLORS[role]?.text || tfColor(key) }}>{label}</span>
          ))}
        </div>

        <div style={{ flex: 1 }}>
          {metricRows.map((metric, i) => {
            const rowBg = i % 2 === 1 ? 'var(--color-row-alt)' : 'transparent'
            return (
              <div key={metric.label} className="grid px-3 py-1.5 items-center font-mono" style={{ gridTemplateColumns: GRID_COLUMNS, backgroundColor: rowBg, borderBottom: `1px solid ${C.borderDark}`, opacity: nodeStale ? 0.55 : 1, transition: 'opacity 0.3s ease' }}>
                <span style={{ color: typeof metric.color === 'function' ? C.label : metric.color, fontWeight: 800, fontSize: '10.5px' }}>{metric.label}</span>
                {FOOTPRINT_TFS.map(({ key }) => {
                  const tfRow = byTf[key]
                  const color = typeof metric.color === 'function' ? metric.color(tfRow) : metric.color
                  return (
                    <span key={key} className="text-right" style={{ color, fontWeight: 800, fontSize: '11px' }}>
                      {metric.value(tfRow)}
                    </span>
                  )
                })}
              </div>
            )
          })}

          <div
            className="px-3 py-1.5 flex items-center justify-between border-t border-b border-border"
            style={{
              backgroundColor: 'var(--color-surface-2)',
            }}
          >
            <span className="text-[9.5px] uppercase tracking-wider font-bold" style={{ color: C.blue }}>
              Contexto global
            </span>
            <span className="text-[8.5px] uppercase tracking-wider font-semibold text-fg-dim">
              No depende de TF
            </span>
          </div>

          <div className="grid grid-cols-2" style={{ borderBottom: `1px solid ${C.borderDark}` }}>
            {globalRows.map((row, i) => (
              <div
                key={row.label}
                className="px-3 py-1.5 font-mono"
                style={{
                  opacity: nodeStale && row.label !== 'OrderBook' ? 0.55 : 1,
                  transition: 'opacity 0.3s ease',
                  gridColumn: row.span === 2 ? 'span 2' : 'auto',
                  borderRight: row.span === 2 ? 'none' : (i % 2 === 0 ? `1px solid ${C.borderDark}` : 'none'),
                  borderBottom: i < globalRows.length - 1 ? `1px solid ${C.borderDark}` : 'none',
                  backgroundColor: i % 3 === 0 ? 'var(--color-row-alt)' : 'transparent',
                }}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 min-w-0">
                    {row.accent ? <span className="h-2 w-2 rounded-full shrink-0" style={{ backgroundColor: row.accent }} /> : null}
                    <div className="text-[9px] uppercase tracking-wider truncate font-bold" style={{ color: C.dimLabel }}>{row.label}</div>
                  </div>
                  {row.badge ? (
                    <span
                      className="shrink-0 rounded px-1.5 py-0.5 text-[8px] uppercase tracking-widest font-bold"
                      style={{ color: row.badgeColor, backgroundColor: `${row.badgeColor}1a`, border: `1px solid ${row.badgeColor}33` }}
                      title={row.badgeTitle}
                    >
                      {row.badge}
                    </span>
                  ) : null}
                </div>
                {row.type === 'longShortBar' ? (
                  <div className="mt-2">
                    <div className="flex items-end justify-between gap-3 font-mono">
                      <span className="text-[10px] font-bold" style={{ color: C.green }}>
                        Longs: {fmtPlainPct(row.longPct, 1)}
                      </span>
                      <span className="text-[11px] font-bold" style={{ color: 'var(--color-text)' }}>
                        Ratio: {fmt(row.ratio, 3)}
                      </span>
                      <span className="text-[10px] font-bold" style={{ color: C.red }}>
                        Shorts: {fmtPlainPct(row.shortPct, 1)}
                      </span>
                    </div>
                    <div className="mt-1.5 h-3 rounded overflow-hidden flex" style={{ backgroundColor: C.borderDark }}>
                      {row.longPct != null && row.shortPct != null ? (
                        <>
                          <div style={{ width: `${clampPct(row.longPct)}%`, backgroundColor: C.green, transition: 'width 0.3s ease' }} />
                          <div style={{ width: `${clampPct(row.shortPct)}%`, backgroundColor: C.red, transition: 'width 0.3s ease' }} />
                        </>
                      ) : (
                        // Sin datos: relleno neutro tenue, distinguible de un 0%/0% real.
                        <div style={{ width: '100%', backgroundColor: 'rgba(148,163,184,0.12)' }} title="Sin datos" />
                      )}
                    </div>
                  </div>
                ) : row.type === 'whalePair' ? (
                  <div className="mt-1.5 grid grid-cols-2 gap-2">
                    {row.items.map((item) => {
                      const hasPct = hasWhalePct(item.stats)
                      const color = hasPct ? whaleDominantColor(item.stats?.dominant) : C.dimLabel
                      const totalPct = clampPct(item.stats?.total_whale_pct)
                      return (
                        <div key={item.label} className="rounded px-2 py-1.5" style={{ backgroundColor: 'var(--color-panel-alt)', border: `1px solid ${C.borderDark}` }}>
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-[8.5px] uppercase tracking-wider font-semibold" style={{ color: C.dimLabel }}>{item.label}</span>
                            <span className="text-[8px] uppercase tracking-widest font-bold" style={{ color }}>{hasPct ? (item.stats?.dominant || 'NEUTRO') : 'SIN DATA'}</span>
                          </div>
                          <div className="mt-1 truncate" style={{ color, fontWeight: 800, fontSize: '11px' }} title={whaleSummary(item.stats)}>
                            {whaleSummary(item.stats)}
                          </div>
                          <div className="mt-1 h-1 rounded overflow-hidden" style={{ backgroundColor: C.borderDark }}>
                            <div style={{ width: `${totalPct}%`, height: '100%', backgroundColor: color }} />
                          </div>
                        </div>
                      )
                    })}
                  </div>
                ) : row.items ? (
                  <div className="mt-1 grid grid-cols-3 gap-2">
                    {row.items.map((item) => (
                      <div key={item.label} className="min-w-0 rounded px-1.5 py-1" style={{ backgroundColor: 'var(--color-panel-alt)', border: `1px solid ${C.borderDark}` }}>
                        <div className="text-[8.5px] uppercase tracking-wider font-semibold" style={{ color: C.dimLabel }}>{item.label}</div>
                        {item.levels ? (
                          <div className="mt-0.5 grid gap-0.5">
                            {item.levels.map((level) => (
                              <div key={level.label} className="flex items-center justify-between gap-1" title={`${level.label} ${level.value}`}>
                                <span className="text-[8.5px]" style={{ color: C.dimLabel, fontWeight: 600 }}>{level.label}</span>
                                <span className="truncate" style={{ color: level.color, fontWeight: 800, fontSize: '10px' }}>{level.value}</span>
                              </div>
                            ))}
                          </div>
                        ) : (
                          <div className="mt-0.5 truncate" style={{ color: item.color, fontWeight: 800, fontSize: '11px' }} title={item.tooltip ?? item.value}>
                            {item.value}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="mt-0.5 truncate" style={{ color: row.color, fontWeight: 800, fontSize: '11px' }} title={row.value}>
                    {row.value}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}

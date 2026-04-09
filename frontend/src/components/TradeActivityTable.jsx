import useStore from '../hooks/useStore'
import { tfColor } from '../utils/colors'

const TFS = ['5m', '15m', '1h', '4h', '1D', '1W']

function regimeColor(regime) {
  switch (regime) {
    case 'FRENZY': return '#ef4444'
    case 'ACTIVE': return '#f59e0b'
    case 'NORMAL': return '#94a3b8'
    case 'QUIET': return '#3b82f6'
    case 'DEAD': return '#475569'
    default: return '#94a3b8'
  }
}

function regimeBg(regime) {
  switch (regime) {
    case 'FRENZY': return 'rgba(239,68,68,0.15)'
    case 'ACTIVE': return 'rgba(245,158,11,0.1)'
    default: return 'transparent'
  }
}

function divColor(div) {
  switch (div) {
    case 'WHALE': return '#f59e0b'   // yellow - institutional
    case 'RETAIL': return '#ef4444'  // red - noise
    case 'NEUTRAL': return '#475569'
    default: return '#475569'
  }
}

function divBg(div) {
  switch (div) {
    case 'WHALE': return 'rgba(245,158,11,0.15)'
    case 'RETAIL': return 'rgba(239,68,68,0.1)'
    default: return 'transparent'
  }
}

function trendIcon(increasing) {
  switch (increasing) {
    case 'SURGE': return '⬆⬆'
    case 'RISING': return '⬆'
    case 'NORMAL': return '—'
    case 'DECLINING': return '⬇'
    case 'DRY': return '⬇⬇'
    default: return '—'
  }
}

function trendColor(increasing) {
  switch (increasing) {
    case 'SURGE': return '#22c55e'
    case 'RISING': return '#4ade80'
    case 'NORMAL': return '#94a3b8'
    case 'DECLINING': return '#f59e0b'
    case 'DRY': return '#ef4444'
    default: return '#94a3b8'
  }
}

function fmtNum(val) {
  if (val == null) return '—'
  if (val >= 1000000) return `${(val / 1000000).toFixed(1)}M`
  if (val >= 1000) return `${(val / 1000).toFixed(1)}K`
  return val.toFixed(0)
}

export default function TradeActivityTable() {
  const indicators = useStore((s) => s.indicators)
  const general = indicators?.general || {}

  const rows = TFS.map((tf) => ({
    tf,
    trades: general[`trades_${tf}`],
    avg: general[`trades_${tf}_avg`],
    zscore: general[`trades_${tf}_zscore`],
    percentile: general[`trades_${tf}_percentile`],
    unusual: general[`trades_${tf}_unusual`],
    increasing: general[`trades_${tf}_increasing`],
    regime: general[`trades_${tf}_regime`],
    divergence: general[`trades_${tf}_vol_divergence`],
    lookback: general[`trades_${tf}_lookback`],
  }))

  return (
    <div className="rounded" style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b', height: '100%', width: '100%', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      {/* Header */}
      <div className="px-4 py-2 flex items-center gap-2" style={{ borderBottom: '1px solid #1e293b' }}>
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#06b6d4' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">
          TRADE ACTIVITY
        </span>
      </div>

      {/* Column Headers */}
      <div className="font-mono text-xs" style={{ flex: 1 }}>
        <div
          className="grid px-3 py-1 font-semibold"
          style={{
            gridTemplateColumns: '2.5fr 2.5fr 2.5fr 1.5fr 2fr 3fr 3fr',
            borderBottom: '1px solid #1e293b',
            color: '#475569',
          }}
        >
          <span>TF</span>
          <span className="text-right">Trades</span>
          <span className="text-right">Avg</span>
          <span className="text-right">P</span>
          <span className="text-center">Trend</span>
          <span className="text-center">Regime</span>
          <span className="text-center">Signal</span>
        </div>

        {/* Rows */}
        {rows.map(({ tf, trades, avg, percentile, unusual, increasing, regime, divergence, lookback }) => (
          <div
            key={tf}
            className="grid px-3 py-1 items-center"
            style={{
              gridTemplateColumns: '2.5fr 2.5fr 2.5fr 1.5fr 2fr 3fr 3fr',
              borderBottom: '1px solid #0d1520',
              backgroundColor: divergence === 'WHALE'
                ? 'rgba(245,158,11,0.06)'
                : unusual
                  ? 'rgba(239,68,68,0.06)'
                  : 'transparent',
            }}
          >
            <span style={{ color: tfColor(tf), fontWeight: 600 }}>
              {tf}
              {lookback && (
                <span style={{ color: '#334155', fontSize: '0.6rem', marginLeft: '2px' }}>
                  {lookback}
                </span>
              )}
            </span>
            <span className="text-right" style={{ color: unusual ? '#ef4444' : '#e2e8f0' }}>
              {fmtNum(trades)}{unusual ? ' !' : ''}
            </span>
            <span className="text-right" style={{ color: '#64748b' }}>{fmtNum(avg)}</span>
            <span className="text-right" style={{ color: '#94a3b8' }}>
              {percentile != null ? `P${percentile}` : '—'}
            </span>
            <span className="text-center" style={{ color: trendColor(increasing) }}>
              {trendIcon(increasing)}
            </span>
            <span
              className="text-center rounded px-1"
              style={{
                color: regimeColor(regime),
                backgroundColor: regimeBg(regime),
                fontSize: '0.65rem',
                fontWeight: 600,
              }}
            >
              {regime || '—'}
            </span>
            <span
              className="text-center rounded px-1"
              style={{
                color: divColor(divergence),
                backgroundColor: divBg(divergence),
                fontSize: '0.65rem',
                fontWeight: 600,
              }}
            >
              {divergence || '—'}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}

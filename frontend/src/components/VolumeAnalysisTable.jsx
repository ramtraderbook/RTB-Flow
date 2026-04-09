import useStore from '../hooks/useStore'
import { tfColor } from '../utils/colors'

const TFS = ['5m', '15m', '1h', '4h', '1D', '1W']

// Color coding for regime
function regimeColor(regime) {
  switch (regime) {
    case 'EXPLOSIVE': return '#ef4444'
    case 'HIGH': return '#f59e0b'
    case 'NORMAL': return '#94a3b8'
    case 'LOW': return '#3b82f6'
    case 'DEAD': return '#475569'
    default: return '#94a3b8'
  }
}

function regimeBg(regime) {
  switch (regime) {
    case 'EXPLOSIVE': return 'rgba(239,68,68,0.15)'
    case 'HIGH': return 'rgba(245,158,11,0.1)'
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

function fmtVol(val) {
  if (val == null) return '—'
  if (val >= 1000) return `${(val / 1000).toFixed(1)}K`
  return val.toFixed(2)
}

function fmtPct(val) {
  if (val == null) return '—'
  return `P${val}`
}

function fmtZscore(val) {
  if (val == null) return '—'
  const sign = val >= 0 ? '+' : ''
  return `${sign}${val.toFixed(1)}σ`
}

function zscoreColor(val) {
  if (val == null) return '#475569'
  if (val >= 2) return '#ef4444'
  if (val >= 1) return '#f59e0b'
  if (val <= -1) return '#3b82f6'
  return '#94a3b8'
}

export default function VolumeAnalysisTable() {
  const indicators = useStore((s) => s.indicators)
  const general = indicators?.general || {}

  const rows = TFS.map((tf) => ({
    tf,
    volume: general[`volume_${tf}`],
    avg: general[`volume_${tf}_avg`],
    zscore: general[`volume_${tf}_zscore`],
    percentile: general[`volume_${tf}_percentile`],
    unusual: general[`volume_${tf}_unusual`],
    increasing: general[`volume_${tf}_increasing`],
    regime: general[`volume_${tf}_regime`],
    lookback: general[`volume_${tf}_lookback`],
  }))

  return (
    <div className="rounded" style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b', height: '100%', width: '100%', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      {/* Header */}
      <div className="px-4 py-2 flex items-center justify-between" style={{ borderBottom: '1px solid #1e293b' }}>
        <div className="flex items-center gap-2">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: '#a78bfa' }} />
          <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">
            VOLUME ANALYSIS
          </span>
        </div>
      </div>

      {/* Column Headers */}
      <div className="font-mono text-xs" style={{ flex: 1 }}>
        <div
          className="grid px-3 py-1 font-semibold"
          style={{
            gridTemplateColumns: '2.5fr 3fr 3fr 2fr 1.5fr 2fr 3fr',
            borderBottom: '1px solid #1e293b',
            color: '#475569',
          }}
        >
          <span>TF</span>
          <span className="text-right">Vol</span>
          <span className="text-right">Avg</span>
          <span className="text-right">Z</span>
          <span className="text-right">P</span>
          <span className="text-center">Trend</span>
          <span className="text-center">Regime</span>
        </div>

        {/* Rows */}
        {rows.map(({ tf, volume, avg, zscore, percentile, unusual, increasing, regime, lookback }) => (
          <div
            key={tf}
            className="grid px-3 py-1 items-center"
            style={{
              gridTemplateColumns: '2.5fr 3fr 3fr 2fr 1.5fr 2fr 3fr',
              borderBottom: '1px solid #0d1520',
              backgroundColor: unusual ? 'rgba(239,68,68,0.08)' : 'transparent',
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
              {fmtVol(volume)}{unusual ? ' !' : ''}
            </span>
            <span className="text-right" style={{ color: '#64748b' }}>{fmtVol(avg)}</span>
            <span className="text-right" style={{ color: zscoreColor(zscore) }}>
              {fmtZscore(zscore)}
            </span>
            <span className="text-right" style={{ color: '#94a3b8' }}>{fmtPct(percentile)}</span>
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
          </div>
        ))}
      </div>
    </div>
  )
}

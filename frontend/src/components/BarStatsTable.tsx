import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { tfColor } from '../utils/colors'
import { formatNumber } from '../utils/format'
import { pickByPrefix } from '../utils/selectors'

function fmtVol(val) {
  if (!val) return '—'
  if (val >= 1000) return `${formatNumber(val / 1000, 1)}K`
  return formatNumber(val, 2)
}

function fmtDelta(val) {
  if (val == null) return '—'
  const sign = val >= 0 ? '+' : ''
  if (Math.abs(val) >= 1000) return `${sign}${formatNumber(val / 1000, 1)}K`
  return `${sign}${formatNumber(val, 2)}`
}

const TFS = ['5m', '15m', '1h', '4h', '1D']

// Lee exclusivamente bar_stats_{tf}_current/avg_delta/avg_volume.
// Prefijo 'bar_stats_' cubre 100%.
const BAR_STATS_TABLE_PREFIXES = ['bar_stats_']

export default function BarStatsTable() {
  const general = useStore(useShallow((s) => pickByPrefix(s.indicators?.general || {}, BAR_STATS_TABLE_PREFIXES)))

  const rows = TFS.map((tf) => {
    const current = general[`bar_stats_${tf}_current`] || {}
    const avgDelta = general[`bar_stats_${tf}_avg_delta`]
    const avgVol = general[`bar_stats_${tf}_avg_volume`]
    return { tf, current, avgDelta, avgVol }
  })

  return (
    <div className="rounded bg-panel-alt border border-border">
      <div className="px-4 py-2 flex items-center gap-2 border-b border-border">
        <div className="w-1 h-4 rounded" style={{ backgroundColor: 'var(--color-primary)' }} />
        <span className="text-sm font-semibold tracking-widest text-fg-dim">Bar Statistics</span>
      </div>

      <div className="font-mono text-xs">
        <div className="grid px-3 py-1 font-semibold border-b border-border text-fg-muted" style={{ gridTemplateColumns: '40px 1fr 1fr 1fr 60px' }}>
          <span>TF</span>
          <span className="text-right pr-2">Delta</span>
          <span className="text-right pr-2">Buy Vol</span>
          <span className="text-right pr-2">Sell Vol</span>
          <span className="text-right">Rango%</span>
        </div>
        {rows.map(({ tf, current }) => {
          const delta = current.delta
          const deltaColor = delta == null ? 'var(--color-text-muted)' : delta >= 0 ? '#22c55e' : '#f43f5e'
          return (
            <div key={tf} className="grid px-3 py-1" style={{ gridTemplateColumns: '40px 1fr 1fr 1fr 60px', borderBottom: '1px solid var(--color-border-row)' }}>
              <span style={{ color: tfColor(tf), fontWeight: 600 }}>{tf}</span>
              <span className="text-right pr-2" style={{ color: deltaColor }}>{fmtDelta(delta)}</span>
              <span className="text-right pr-2" style={{ color: '#3b82f6' }}>{fmtVol(current.buy_volume)}</span>
              <span className="text-right pr-2" style={{ color: '#f43f5e' }}>{fmtVol(current.sell_volume)}</span>
              <span className="text-right" style={{ color: 'var(--color-neutral)' }}>{current.range_pct != null ? `${formatNumber(current.range_pct, 2)}%` : '—'}</span>
            </div>
          )
        })}
      </div>

      {/* Footer: promedios 24 barras del 1D */}
      <div className="px-3 py-1 text-xs flex gap-4 border-t border-border text-fg-muted">
        <span>Avg Delta 24 barras (1D): <span style={{ color: 'var(--color-neutral)' }}>{fmtDelta(general['bar_stats_1D_avg_delta'])}</span></span>
        <span>Avg Vol: <span style={{ color: 'var(--color-neutral)' }}>{fmtVol(general['bar_stats_1D_avg_volume'])}</span></span>
      </div>
    </div>
  )
}

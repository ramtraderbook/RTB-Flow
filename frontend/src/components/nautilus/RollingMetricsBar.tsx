/**
 * RollingMetricsBar — 4 metric cards in a horizontal bar.
 *
 * Props:
 *   metrics — { drawdown_max_pct, win_rate, profit_factor, avg_duration_s }
 *             from snapshot.rolling_metrics
 *   tradeCount — total number of closed trades
 */
import { formatNumber } from '../../utils/format'

const CARD = {
  background: 'var(--color-panel-alt)',
  borderRadius: 6,
  padding: '10px 14px',
  flex: 1,
  minWidth: 0,
}

const LABEL = {
  color: 'var(--color-text-muted)',
  fontSize: 10,
  fontFamily: 'monospace',
  letterSpacing: '0.07em',
  textTransform: 'uppercase',
  marginBottom: 4,
}

const VALUE = {
  fontFamily: 'monospace',
  fontWeight: 700,
  fontSize: 16,
}

function fmtDuration(s) {
  if (!s && s !== 0) return '—'
  const sec = Math.round(s)
  if (sec >= 3600) {
    const h = Math.floor(sec / 3600)
    const m = Math.floor((sec % 3600) / 60)
    return `${h}h ${m}m`
  }
  if (sec >= 60) {
    const m = Math.floor(sec / 60)
    const r = sec % 60
    return `${m}m ${r}s`
  }
  return `${sec}s`
}

function MetricCard({ label, value, color = 'var(--color-text)', sub }: { label: any; value: any; color?: string; sub?: any }) {
  return (
    <div className="border border-border" style={CARD}>
      <div style={LABEL}>{label}</div>
      <div style={{ ...VALUE, color }}>{value}</div>
      {sub && <div className="text-fg-muted" style={{ fontSize: 10, fontFamily: 'monospace', marginTop: 2 }}>{sub}</div>}
    </div>
  )
}

export default function RollingMetricsBar({ metrics, tradeCount }) {
  if (!metrics) {
    return (
      <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
        {['DRAWDOWN', 'WIN RATE', 'PROFIT FACTOR', 'AVG DURATION'].map((label) => (
          <MetricCard key={label} label={label} value="—" />
        ))}
      </div>
    )
  }

  const { drawdown_max_pct, win_rate, profit_factor, avg_duration_s } = metrics
  const count = tradeCount ?? 0

  const ddColor = drawdown_max_pct > 20 ? '#f43f5e' : drawdown_max_pct > 10 ? '#f59e0b' : '#22c55e'
  const wrColor = win_rate >= 55 ? '#22c55e' : win_rate >= 45 ? '#f59e0b' : '#f43f5e'
  const pfColor = profit_factor >= 1.5 ? '#22c55e' : profit_factor >= 1.0 ? '#f59e0b' : '#f43f5e'

  return (
    <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
      <MetricCard
        label="Max Drawdown"
        value={`${formatNumber(drawdown_max_pct, 1)}%`}
        color={ddColor}
      />
      <MetricCard
        label="Win Rate"
        value={`${formatNumber(win_rate, 1)}%`}
        color={wrColor}
        sub={`${count} trades`}
      />
      <MetricCard
        label="Profit Factor"
        value={profit_factor > 0 ? formatNumber(profit_factor, 2) : '—'}
        color={pfColor}
      />
      <MetricCard
        label="Avg Duration"
        value={fmtDuration(avg_duration_s)}
        color="#94a3b8"
      />
    </div>
  )
}

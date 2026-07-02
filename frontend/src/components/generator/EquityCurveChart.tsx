import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  ReferenceLine,
} from 'recharts'
import { formatNumber, formatPrice } from '../../utils/formatNumber'

function shortTime(ms: any) {
  if (!ms) return '—'
  const d = new Date(ms)
  if (isNaN(d.getTime())) return '—'
  return new Intl.DateTimeFormat('es-AR', {
    day: '2-digit',
    month: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(d)
}

function CustomTooltip({ active, payload, label }: { active?: any; payload?: any; label?: any }) {
  if (!active || !payload?.length) return null
  return (
    <div className="bg-panel-alt border border-border" style={{
      borderRadius: 4,
      padding: '6px 8px',
      color: '#e5e7eb',
      fontFamily: 'monospace',
      fontSize: 11,
    }}>
      <div className="text-fg-dim" style={{ marginBottom: 2 }}>{shortTime(label)}</div>
      <div style={{ color: '#22d3ee' }}>{formatPrice(payload[0].value)}</div>
    </div>
  )
}

interface EquityCurveChartProps {
  curve?: any
  entryTime?: any
  exitTime?: any
  exitColor?: string
}

export default function EquityCurveChart({ curve, entryTime, exitTime, exitColor = '#22c55e' }: EquityCurveChartProps) {
  if (!curve || curve.length === 0) {
    return (
      <div className="bg-panel-alt border border-border text-fg-muted" style={{
        height: 220,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        borderRadius: 6,
        fontFamily: 'monospace',
        fontSize: 12,
      }}>
        Sin equity curve disponible
      </div>
    )
  }

  const data = curve.map(([ts, equity]) => ({ ts, equity }))

  return (
    <div className="bg-panel-alt border border-border" style={{ height: 280, borderRadius: 6, padding: 8 }}>
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 12, right: 10, bottom: 6, left: 0 }}>
          <CartesianGrid stroke="var(--color-border)" strokeDasharray="3 3" />
          <XAxis
            dataKey="ts"
            type="number"
            domain={['dataMin', 'dataMax']}
            tickFormatter={shortTime}
            tick={{ fill: '#64748b', fontSize: 10 }}
            stroke="#334155"
          />
          <YAxis
            tickFormatter={(v) => formatNumber(v, 0)}
            tick={{ fill: '#64748b', fontSize: 10 }}
            stroke="#334155"
            width={56}
          />
          <Tooltip content={<CustomTooltip />} />
          {entryTime && (
            <ReferenceLine
              x={entryTime}
              stroke="#22c55e"
              strokeDasharray="4 4"
              label={{ value: 'ENTRY', fill: '#22c55e', fontSize: 10, position: 'top' }}
            />
          )}
          {exitTime && (
            <ReferenceLine
              x={exitTime}
              stroke={exitColor}
              strokeDasharray="4 4"
              label={{ value: 'EXIT', fill: exitColor, fontSize: 10, position: 'top' }}
            />
          )}
          <Line type="monotone" dataKey="equity" stroke="#22d3ee" strokeWidth={2} dot={false} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  )
}

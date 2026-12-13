/**
 * OHLCChart — Price line chart (close price) with VWAP/VPOC/VAH/VAL overlays.
 *
 * Uses recharts LineChart — no additional dependencies needed.
 * Shows close price from snapshot.ohlc_5m ring buffer (last 200 5m bars).
 * Overlays: vwap_session, vpoc_4h, vah_4h, val_4h as reference lines.
 *
 * Props:
 *   bars       — array from snapshot.ohlc_5m: [{ ts_ms, open, high, low, close, vwap, vpoc_4h, vah_4h, val_4h }]
 *   indicators — snapshot.indicators (for current reference line values)
 */
import { useMemo } from 'react'
import {
  LineChart, Line, XAxis, YAxis, Tooltip, ReferenceLine,
  ResponsiveContainer, CartesianGrid, Legend,
} from 'recharts'
import { formatNumber } from '../../utils/format'

function fmtAxisTime(ts) {
  if (!ts) return ''
  return new Intl.DateTimeFormat('es-AR', {
    hour: '2-digit', minute: '2-digit', hour12: false,
  }).format(new Date(ts))
}

function CustomTooltip({ active, payload, label: _label }: { active?: any; payload?: any; label?: any }) {
  if (!active || !payload || !payload.length) return null
  const d = payload[0]?.payload
  if (!d) return null
  return (
    <div className="border border-border" style={{
      background: 'var(--color-panel-alt)',
      borderRadius: 6,
      padding: '8px 12px',
      fontFamily: 'monospace',
      fontSize: 11,
    }}>
      <div style={{ color: 'var(--color-text-muted)', marginBottom: 4 }}>{fmtAxisTime(d.ts_ms)}</div>
      <div className="text-fg">O: ${formatNumber(d.open, 2)}</div>
      <div style={{ color: '#22c55e' }}>H: ${formatNumber(d.high, 2)}</div>
      <div style={{ color: '#f43f5e' }}>L: ${formatNumber(d.low, 2)}</div>
      <div style={{ color: '#93c5fd', fontWeight: 700 }}>C: ${formatNumber(d.close, 2)}</div>
      {d.vwap > 0 && <div style={{ color: '#f59e0b', marginTop: 2 }}>VWAP: ${formatNumber(d.vwap, 2)}</div>}
    </div>
  )
}

export default function OHLCChart({ bars = [], indicators = {} as Record<string, any> }) {
  const data = useMemo(() => bars, [bars])

  // Current reference line values (from latest indicators or last bar)
  const lastBar = bars[bars.length - 1]
  const vpoc = indicators?.vpoc_4h ?? lastBar?.vpoc_4h ?? 0
  const vah = indicators?.vah_4h ?? lastBar?.vah_4h ?? 0
  const val = indicators?.val_4h ?? lastBar?.val_4h ?? 0
  const vwap = indicators?.vwap_session ?? lastBar?.vwap ?? 0

  // Auto Y domain with 0.5% padding
  const { minY, maxY } = useMemo(() => {
    if (!data.length) return { minY: undefined, maxY: undefined }
    const lows = data.map((d) => d.low).filter(Boolean)
    const highs = data.map((d) => d.high).filter(Boolean)
    const levels = [vpoc, vah, val, vwap].filter(Boolean)
    const allMin = Math.min(...lows, ...levels)
    const allMax = Math.max(...highs, ...levels)
    const pad = (allMax - allMin) * 0.005
    return { minY: Math.floor(allMin - pad), maxY: Math.ceil(allMax + pad) }
  }, [data, vpoc, vah, val, vwap])

  if (data.length === 0) {
    return (
      <div className="text-fg-muted" style={{
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        height: 220, fontFamily: 'monospace', fontSize: 12,
      }}>
        Waiting for price data...
      </div>
    )
  }

  return (
    <ResponsiveContainer width="100%" height={220}>
      <LineChart data={data} margin={{ top: 4, right: 12, left: 0, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" />
        <XAxis
          dataKey="ts_ms"
          tickFormatter={fmtAxisTime}
          tick={{ fill: 'var(--color-fg-muted)', fontSize: 9, fontFamily: 'monospace' }}
          tickLine={false}
          interval="preserveStartEnd"
        />
        <YAxis
          domain={[minY, maxY]}
          tickFormatter={(v) => `$${formatNumber(v, 0)}`}
          tick={{ fill: 'var(--color-fg-muted)', fontSize: 9, fontFamily: 'monospace' }}
          tickLine={false}
          axisLine={false}
          width={64}
        />
        <Tooltip content={<CustomTooltip />} />

        {/* Price line */}
        <Line
          type="linear"
          dataKey="close"
          stroke="#93c5fd"
          dot={false}
          strokeWidth={1.5}
          name="Close"
          isAnimationActive={false}
        />

        {/* VWAP session — amber */}
        {vwap > 0 && (
          <ReferenceLine
            y={vwap}
            stroke="#f59e0b"
            strokeDasharray="6 3"
            strokeWidth={1}
            label={{ value: 'VWAP', fill: '#f59e0b', fontSize: 9, fontFamily: 'monospace', position: 'insideTopRight' }}
          />
        )}

        {/* VPOC 4h — purple */}
        {vpoc > 0 && (
          <ReferenceLine
            y={vpoc}
            stroke="#a78bfa"
            strokeDasharray="4 4"
            strokeWidth={1}
            label={{ value: 'VPOC', fill: '#a78bfa', fontSize: 9, fontFamily: 'monospace', position: 'insideTopRight' }}
          />
        )}

        {/* VAH 4h — green dashed */}
        {vah > 0 && (
          <ReferenceLine
            y={vah}
            stroke="#22c55e"
            strokeDasharray="4 4"
            strokeWidth={1}
            label={{ value: 'VAH', fill: '#22c55e', fontSize: 9, fontFamily: 'monospace', position: 'insideTopRight' }}
          />
        )}

        {/* VAL 4h — red dashed */}
        {val > 0 && (
          <ReferenceLine
            y={val}
            stroke="#f43f5e"
            strokeDasharray="4 4"
            strokeWidth={1}
            label={{ value: 'VAL', fill: '#f43f5e', fontSize: 9, fontFamily: 'monospace', position: 'insideTopRight' }}
          />
        )}
      </LineChart>
    </ResponsiveContainer>
  )
}

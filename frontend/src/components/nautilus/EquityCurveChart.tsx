import { useMemo, useRef, useState } from 'react'
import type { EquityPoint } from './nautilusApi'
import { formatNumber, formatTimestamp } from '../../utils/formatNumber'

interface EquityCurveChartProps {
  equity: EquityPoint[] | undefined | null
  /** Starting capital, for the dashed baseline. Falls back to the first point. */
  startingCapital?: number
}

interface Normalized {
  equity: number
  peak: number
  timestamp: number | null
  ddPct: number
}

// Fixed drawing space. CSS scales the <svg> to its container width; strokes stay
// crisp via vector-effect="non-scaling-stroke" rather than preserveAspectRatio,
// which would shear the line.
const VB_W = 800
const VB_H = 240
const M_LEFT = 60
const M_RIGHT = 14
const M_TOP = 12
const M_BOTTOM = 24
const PLOT_W = VB_W - M_LEFT - M_RIGHT
const PLOT_H = VB_H - M_TOP - M_BOTTOM
const GRID_LINES = 4

function normalize(raw: EquityPoint[]): Normalized[] {
  const out: Normalized[] = []
  let peak = -Infinity
  for (const p of raw) {
    const equity = typeof p === 'number' ? p : Number(p?.equity)
    if (!Number.isFinite(equity)) continue
    const timestamp =
      typeof p === 'number' ? null : p?.timestamp != null ? Number(p.timestamp) : null
    peak = Math.max(peak, equity)
    const ddPct = peak > 0 ? ((equity - peak) / peak) * 100 : 0
    out.push({ equity, peak, timestamp, ddPct })
  }
  return out
}

export default function EquityCurveChart({ equity, startingCapital }: EquityCurveChartProps) {
  const svgRef = useRef<SVGSVGElement | null>(null)
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)

  const data = useMemo(() => normalize(equity || []), [equity])

  const geom = useMemo(() => {
    if (data.length < 2) return null
    const baseline =
      startingCapital != null && Number.isFinite(startingCapital)
        ? startingCapital
        : data[0].equity
    let min = Math.min(baseline, ...data.map((d) => d.equity))
    let max = Math.max(baseline, ...data.map((d) => d.peak))
    if (max - min < 1e-9) {
      min -= 1
      max += 1
    }
    const range = max - min
    const x = (i: number) => M_LEFT + (i / (data.length - 1)) * PLOT_W
    const y = (v: number) => M_TOP + (1 - (v - min) / range) * PLOT_H
    return { min, max, range, baseline, x, y }
  }, [data, startingCapital])

  if (!geom) return null

  const { min, max, baseline, x, y } = geom
  const first = data[0].equity
  const last = data[data.length - 1].equity
  const lineColor = last >= first ? 'var(--color-positive)' : 'var(--color-negative)'

  const linePath = data.map((d, i) => `${i === 0 ? 'M' : 'L'}${x(i)},${y(d.equity)}`).join(' ')

  // Drawdown region: down the running-peak line, back along the equity line.
  const ddPath =
    data.map((d, i) => `${i === 0 ? 'M' : 'L'}${x(i)},${y(d.peak)}`).join(' ') +
    ' ' +
    data
      .slice()
      .reverse()
      .map((d, ri) => {
        const i = data.length - 1 - ri
        return `L${x(i)},${y(d.equity)}`
      })
      .join(' ') +
    ' Z'

  const gridValues = Array.from({ length: GRID_LINES }, (_, t) => min + (t / (GRID_LINES - 1)) * (max - min))

  const xTickIdx = [0, Math.floor((data.length - 1) / 2), data.length - 1]
  const xTickAnchors: Array<'start' | 'middle' | 'end'> = ['start', 'middle', 'end']

  const handleMove = (evt: React.MouseEvent<SVGSVGElement>) => {
    const rect = svgRef.current?.getBoundingClientRect()
    if (!rect || rect.width === 0) return
    const frac = (evt.clientX - rect.left) / rect.width
    const px = frac * VB_W
    const rel = (px - M_LEFT) / PLOT_W
    const idx = Math.round(rel * (data.length - 1))
    if (idx < 0 || idx >= data.length) {
      setHoverIdx(null)
      return
    }
    setHoverIdx(idx)
  }

  const hover = hoverIdx != null ? data[hoverIdx] : null
  // Tooltip flips to the left of the crosshair past the midpoint so it never
  // clips the right edge of the container.
  const hoverLeftPct = hover ? (x(hoverIdx as number) / VB_W) * 100 : 0
  const tooltipRight = hoverLeftPct > 62

  return (
    <div style={{ position: 'relative', width: '100%', fontFamily: 'var(--font-mono)' }}>
      <svg
        ref={svgRef}
        viewBox={`0 0 ${VB_W} ${VB_H}`}
        style={{ width: '100%', height: 'auto', display: 'block' }}
        onMouseMove={handleMove}
        onMouseLeave={() => setHoverIdx(null)}
      >
        {gridValues.map((v, i) => {
          const gy = y(v)
          return (
            <g key={i}>
              <line
                x1={M_LEFT}
                y1={gy}
                x2={VB_W - M_RIGHT}
                y2={gy}
                stroke="var(--color-border)"
                strokeWidth={1}
                vectorEffect="non-scaling-stroke"
              />
              <text
                x={M_LEFT - 6}
                y={gy + 3}
                textAnchor="end"
                fontSize={10}
                fill="var(--color-text-muted)"
              >
                {formatNumber(v, 0)}
              </text>
            </g>
          )
        })}

        <path d={ddPath} fill="var(--color-negative)" fillOpacity={0.12} stroke="none" />

        <line
          x1={M_LEFT}
          y1={y(baseline)}
          x2={VB_W - M_RIGHT}
          y2={y(baseline)}
          stroke="var(--color-border-strong)"
          strokeWidth={1}
          strokeDasharray="4 3"
          vectorEffect="non-scaling-stroke"
        />

        <path
          d={linePath}
          fill="none"
          stroke={lineColor}
          strokeWidth={1.5}
          strokeLinejoin="round"
          vectorEffect="non-scaling-stroke"
        />

        {xTickIdx.map((idx, i) => {
          const d = data[idx]
          const label = d.timestamp != null ? formatTimestamp(d.timestamp) : `#${idx + 1}`
          return (
            <text
              key={i}
              x={x(idx)}
              y={VB_H - 8}
              textAnchor={xTickAnchors[i]}
              fontSize={10}
              fill="var(--color-text-muted)"
            >
              {label}
            </text>
          )
        })}

        {hover && (
          <>
            <line
              x1={x(hoverIdx as number)}
              y1={M_TOP}
              x2={x(hoverIdx as number)}
              y2={M_TOP + PLOT_H}
              stroke="var(--color-border-strong)"
              strokeWidth={1}
              strokeDasharray="2 2"
              vectorEffect="non-scaling-stroke"
            />
            <circle
              cx={x(hoverIdx as number)}
              cy={y(hover.equity)}
              r={2.5}
              fill={lineColor}
              vectorEffect="non-scaling-stroke"
            />
          </>
        )}
      </svg>

      {hover && (
        <div
          style={{
            position: 'absolute',
            top: 6,
            [tooltipRight ? 'right' : 'left']: `${tooltipRight ? 100 - hoverLeftPct : hoverLeftPct}%`,
            transform: tooltipRight ? 'translateX(-8px)' : 'translateX(8px)',
            pointerEvents: 'none',
            background: 'var(--color-panel)',
            border: '1px solid var(--color-border)',
            borderRadius: 4,
            padding: '5px 8px',
            fontSize: '0.68rem',
            lineHeight: 1.5,
            whiteSpace: 'nowrap',
            zIndex: 5,
          }}
        >
          {hover.timestamp != null && (
            <div style={{ color: 'var(--color-text-muted)' }}>{formatTimestamp(hover.timestamp)}</div>
          )}
          <div style={{ color: 'var(--color-text)' }}>
            {formatNumber(hover.equity, 2)} USDT
          </div>
          <div style={{ color: hover.ddPct < 0 ? 'var(--color-negative)' : 'var(--color-neutral)' }}>
            DD {formatNumber(hover.ddPct, 2)}%
          </div>
        </div>
      )}
    </div>
  )
}

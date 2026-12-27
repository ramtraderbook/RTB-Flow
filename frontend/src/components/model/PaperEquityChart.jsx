import { useState } from 'react'
import { formatSigned } from '../../utils/format'
import { formatUtcDate, formatUtcDateTime } from './modelFormat'
import { percentTicks, signedPct } from './paperFormat'

const W = 600
const H = 220
const LEFT = 58
const PAD = 8

export default function PaperEquityChart({ comparison }) {
  const { paper, model, from, to } = comparison
  const [selected, setSelected] = useState(null)
  const values = [0, ...paper.map((p) => p.pct), ...model.map((p) => p.pct)]
  const ticks = percentTicks(Math.min(...values), Math.max(...values))
  const min = ticks[0]
  const max = ticks[ticks.length - 1]
  const step = ticks[1] - ticks[0]
  const decimals = [0, 1, 2].find((d) => Math.abs(step * 10 ** d - Math.round(step * 10 ** d)) < 1e-6) ?? 2
  const x = (ms) => LEFT + ((ms - from) / Math.max(1, to - from)) * (W - LEFT - PAD)
  const y = (v) => PAD + ((max - v) / (max - min)) * (H - 2 * PAD)
  const path = (rows) => `M${rows.map((p) => `${x(p.ms).toFixed(1)},${y(p.pct).toFixed(1)}`).join(' L')}`

  const last = paper.length - 1
  const sel = selected === null ? last : Math.min(last, selected)
  const point = paper[sel]
  const modelAt = [...model].reverse().find((p) => p.ms <= point.ms)

  const handleMove = (evt) => {
    const rect = evt.currentTarget.getBoundingClientRect()
    if (!rect.width) return
    const at = from + ((((evt.clientX - rect.left) / rect.width) * W - LEFT) / (W - LEFT - PAD)) * (to - from)
    setSelected(paper.reduce((best, p, i) => (Math.abs(p.ms - at) < Math.abs(paper[best].ms - at) ? i : best), 0))
  }
  const handleKeyDown = (evt) => {
    const next = { ArrowLeft: sel - 1, ArrowRight: sel + 1, Home: 0, End: last }[evt.key]
    if (next === undefined) return
    evt.preventDefault()
    setSelected(Math.max(0, Math.min(last, next)))
  }

  return (
    <div className="mp-eq-chart">
      <div className="mp-eq-readout" data-testid="paper-readout">
        <span className="mp-mono">{formatUtcDateTime(point.ms)}</span>
        <span style={{ color: 'var(--color-positive)' }}>Cuenta paper <b>{signedPct(point.pct)}</b></span>
        <span style={{ color: 'var(--color-tf-4h)' }}>Modelo <b>{signedPct(modelAt?.pct)}</b></span>
      </div>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label="Resultado en % de la cuenta paper y del modelo; usá las flechas para recorrer las fechas"
        tabIndex={0}
        onMouseMove={handleMove}
        onMouseLeave={() => setSelected(null)}
        onKeyDown={handleKeyDown}
      >
        {ticks.map((v) => (
          <g key={v}>
            <line className="mp-grid-line" x1={LEFT} x2={W - PAD} y1={y(v)} y2={y(v)} />
            <text className="mp-axis-text" data-testid="paper-tick" x={LEFT - 6} y={y(v) + 4} textAnchor="end">
              {`${formatSigned(v, decimals)} %`}
            </text>
          </g>
        ))}
        <path className="mp-series-equity" d={path(paper)} />
        <path className="mp-series-score" d={path(model)} />
        <line className="mp-cross-v" x1={x(point.ms)} x2={x(point.ms)} y1={PAD} y2={H - PAD} />
        <circle className="mp-cross-dot" cx={x(point.ms)} cy={y(point.pct)} r="3.6" />
      </svg>
      <div className="mp-est-axis">
        <span>{formatUtcDate(from)}</span>
        <span>{formatUtcDate(to)}</span>
      </div>
    </div>
  )
}

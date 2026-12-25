import { useMemo, useState } from 'react'
import { formatNumber } from '../../utils/format'
import {
  formatPlainPct,
  formatSignedPct,
  formatUtcDate,
  isNum,
  niceTicks,
  parseUtcMs,
} from './modelFormat'

const VB_W = 800
const VB_H = 380
const M_LEFT = 60
const M_RIGHT = 16
const X0 = M_LEFT
const XW = VB_W - M_LEFT - M_RIGHT
const TOP_EQ = 34
const H_EQ = 196
const TOP_DD = 270
const H_DD = 68
const AXIS_Y = 356

function tickDecimals(ticks) {
  const frac = ticks.some((v) => Math.abs(v - Math.round(v)) > 1e-9)
  return frac ? 1 : 0
}

function normalizePoints(equity) {
  const rows = Array.isArray(equity) ? equity : []
  const out = []
  let peak = 0
  for (const row of rows) {
    if (!Array.isArray(row) || row.length < 2) continue
    const date = typeof row[0] === 'string' ? row[0] : null
    const ms = parseUtcMs(date)
    const eq = Number(row[1])
    if (!date || ms === null || !Number.isFinite(eq)) continue
    const rawDd = row.length >= 3 ? Number(row[2]) : null
    peak = Math.max(peak, eq)
    const dd = rawDd !== null && Number.isFinite(rawDd) ? Math.abs(rawDd) : Math.max(0, peak - eq)
    out.push({ date, ms, eq, dd })
  }
  return out
}

function resolveStagnation(points, metrics) {
  const days = metrics && isNum(metrics.estanc_dias) ? metrics.estanc_dias : null
  const metricsStart = metrics && typeof metrics.estanc_inicio === 'string' ? metrics.estanc_inicio : null
  const metricsEnd = metrics && typeof metrics.estanc_fin === 'string' ? metrics.estanc_fin : null
  if (metricsStart && metricsEnd && days !== null) {
    return { startDate: metricsStart, endDate: metricsEnd, days }
  }
  let best = { startDate: null, endDate: null, days: null, length: 0 }
  let runStart = null
  let runLast = null
  for (const p of points) {
    if (p.dd > 1e-9) {
      if (!runStart) runStart = p
      runLast = p
      const length = (runLast.ms - runStart.ms) / 86_400_000
      if (length >= best.length) {
        best = {
          startDate: runStart.date,
          endDate: runLast.date,
          days: days !== null ? days : Math.round(length),
          length,
        }
      }
    } else {
      runStart = null
      runLast = null
    }
  }
  if (!best.startDate) {
    if (metricsStart && metricsEnd && days !== null) {
      return { startDate: metricsStart, endDate: metricsEnd, days }
    }
    return null
  }
  return { startDate: best.startDate, endDate: best.endDate, days: best.days }
}

export default function ModelEquityChart({
  equity,
  metrics,
  periodId,
  dataTestId = 'backtesting-equity-chart',
  ariaLabel,
}) {
  const points = useMemo(() => normalizePoints(equity), [equity])
  const [selected, setSelected] = useState(null)

  const geom = useMemo(() => {
    if (points.length < 2) return null
    const n = points.length
    const t0 = points[0].ms
    const t1 = points[n - 1].ms
    const xAt = (i) => X0 + (n <= 1 ? 0 : (i / (n - 1)) * XW)
    const xTime = (ms) => {
      if (t1 <= t0) return X0
      const frac = Math.max(0, Math.min(1, (ms - t0) / (t1 - t0)))
      return X0 + frac * XW
    }
    const eqValues = points.map((p) => p.eq)
    const eqMinData = Math.min(0, ...eqValues)
    const eqMaxData = Math.max(0, ...eqValues)
    const pad = Math.max(1, (eqMaxData - eqMinData) * 0.06)
    const eMin = eqMinData - pad
    const eMax = eqMaxData + pad
    const yEq = (v) => TOP_EQ + ((eMax - v) / (eMax - eMin)) * H_EQ
    const eqTicks = niceTicks(eMin, eMax, 5)

    const maxDd = Math.max(0, ...points.map((p) => p.dd))
    const dMin = maxDd > 0 ? -Math.ceil((maxDd * 1.15) / 5) * 5 : -5
    const yDd = (v) => TOP_DD + ((0 - v) / (0 - dMin)) * H_DD
    const ddTicks = niceTicks(dMin, 0, 4)

    const stag = resolveStagnation(points, metrics)
    let stagBand = null
    if (stag && stag.startDate && stag.endDate) {
      const startMs = parseUtcMs(stag.startDate)
      const endMs = parseUtcMs(stag.endDate)
      if (startMs !== null && endMs !== null) {
        const xs = xTime(startMs)
        const xe = xTime(endMs)
        stagBand = {
          x: Math.min(xs, xe),
          width: Math.max(0, Math.abs(xe - xs)),
          label: `Estancamiento: ${formatNumber(stag.days, 0)} días · hasta ${formatUtcDate(stag.endDate)}`,
        }
      }
    }
    return { n, t0, t1, xAt, xTime, eMin, eMax, yEq, eqTicks, dMin, yDd, ddTicks, stagBand }
  }, [points, metrics])

  if (!geom) {
    return <p className="mp-note" data-testid="backtesting-equity-empty">Sin serie de equidad disponible.</p>
  }

  const { n, xAt, yEq, eqTicks, yDd, ddTicks, stagBand } = geom
  const eqPath = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(1)},${yEq(p.eq).toFixed(1)}`).join(' ')
  const ddPath = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(1)},${yDd(-p.dd).toFixed(1)}`).join(' ')
  const ddArea = `M${xAt(0).toFixed(1)},${yDd(0).toFixed(1)} ${ddPath.replace(/^M/, 'L')} L${xAt(n - 1).toFixed(1)},${yDd(0).toFixed(1)} Z`
  const eqDecimals = tickDecimals(eqTicks)
  const ddDecimals = tickDecimals(ddTicks)
  const tickIndexes = Array.from(new Set([
    0,
    Math.round((n - 1) / 3),
    Math.round((2 * (n - 1)) / 3),
    n - 1,
  ]))
  const sel = selected === null ? n - 1 : Math.max(0, Math.min(n - 1, selected))
  const selectedPoint = points[sel]

  const handleMove = (evt) => {
    const rect = evt.currentTarget.getBoundingClientRect()
    if (!rect || rect.width === 0) return
    const frac = (evt.clientX - rect.left) / rect.width
    const idx = Math.round((frac * VB_W - X0) / XW * (n - 1))
    setSelected(Math.max(0, Math.min(n - 1, idx)))
  }

  const handleKeyDown = (evt) => {
    let next = sel
    const step = evt.shiftKey ? 12 : 1
    if (evt.key === 'ArrowLeft') next = sel - step
    else if (evt.key === 'ArrowRight') next = sel + step
    else if (evt.key === 'Home') next = 0
    else if (evt.key === 'End') next = n - 1
    else if (evt.key === 'PageUp') next = sel - 24
    else if (evt.key === 'PageDown') next = sel + 24
    else return
    evt.preventDefault()
    setSelected(Math.max(0, Math.min(n - 1, next)))
  }

  return (
    <div className="mp-eq-chart" data-testid={dataTestId} data-period={periodId || undefined}>
      <div className="mp-eq-readout" data-testid="equity-readout">
        <span className="mp-mono">{formatUtcDate(selectedPoint.date)}</span>
        <span>Equidad acumulada <b className={selectedPoint.eq >= 0 ? 'mp-positive' : 'mp-negative'}>{formatSignedPct(selectedPoint.eq, 2)}</b></span>
        <span>Caída desde el máximo <b className="mp-negative">{formatPlainPct(selectedPoint.dd, 2)}</b></span>
      </div>
      <svg
        data-testid="model-equity-svg"
        viewBox={`0 0 ${VB_W} ${VB_H}`}
        width="100%"
        height={VB_H}
        style={{ width: '100%', height: 'auto', display: 'block' }}
        role="img"
        aria-label={ariaLabel || 'Equidad acumulada y caída desde el máximo en porcentaje; usá las flechas para recorrer los días'}
        tabIndex={0}
        onMouseMove={handleMove}
        onMouseLeave={() => setSelected(null)}
        onKeyDown={handleKeyDown}
      >
        {stagBand && (
          <rect
            data-testid="stagnation-band"
            className="mp-stag-band"
            x={stagBand.x.toFixed(1)}
            y={TOP_EQ - 10}
            width={stagBand.width.toFixed(1)}
            height={(TOP_DD + H_DD) - (TOP_EQ - 10)}
          />
        )}
        <g data-testid="equity-panel">
          <text className="mp-axis-title" x={X0} y={16}>Equidad acumulada · % (curva simple)</text>
          {eqTicks.map((v) => {
            const y = yEq(v)
            if (y < TOP_EQ - 1 || y > TOP_EQ + H_EQ + 1) return null
            return (
              <g key={v}>
                <line className="mp-grid-line" x1={X0} x2={X0 + XW} y1={y.toFixed(1)} y2={y.toFixed(1)} />
                <text className="mp-axis-text" x={X0 - 6} y={(y + 4).toFixed(1)} textAnchor="end">
                  {formatNumber(v, eqDecimals)} %
                </text>
              </g>
            )
          })}
          <path className="mp-series-equity" d={eqPath} />
        </g>
        <g data-testid="drawdown-panel">
          <text className="mp-axis-title" x={X0} y={TOP_DD - 12}>Caída desde el máximo · %</text>
          {ddTicks.map((v) => {
            const y = yDd(v)
            if (y < TOP_DD - 1 || y > TOP_DD + H_DD + 1) return null
            return (
              <g key={v}>
                <line className="mp-grid-line" x1={X0} x2={X0 + XW} y1={y.toFixed(1)} y2={y.toFixed(1)} />
                <text className="mp-axis-text" x={X0 - 6} y={(y + 4).toFixed(1)} textAnchor="end">
                  {formatNumber(v, ddDecimals)} %
                </text>
              </g>
            )
          })}
          <path className="mp-dd-fill" d={ddArea} />
          <path className="mp-series-dd" d={ddPath} />
        </g>
        {stagBand && (
          <text className="mp-marker-label" data-testid="stagnation-label" x={stagBand.x + 6} y={TOP_EQ + 14} fill="var(--color-warning)">
            {stagBand.label}
          </text>
        )}
        <line className="mp-grid-line" x1={X0} x2={X0 + XW} y1={AXIS_Y} y2={AXIS_Y} />
        {tickIndexes.map((idx, i) => {
          const p = points[idx]
          const anchor = idx === 0 ? 'start' : idx === n - 1 ? 'end' : 'middle'
          return (
            <text key={idx} className="mp-axis-text" x={xAt(idx).toFixed(1)} y={AXIS_Y + 16} textAnchor={anchor}>
              {formatUtcDate(p.date)}
            </text>
          )
        })}
        <line className="mp-cross-v" x1={xAt(sel).toFixed(1)} x2={xAt(sel).toFixed(1)} y1={TOP_EQ} y2={TOP_DD + H_DD} />
        <circle className="mp-cross-dot" cx={xAt(sel).toFixed(1)} cy={yEq(selectedPoint.eq).toFixed(1)} r="3.6" />
        <circle className="mp-cross-dot" cx={xAt(sel).toFixed(1)} cy={yDd(-selectedPoint.dd).toFixed(1)} r="3.6" />
      </svg>
    </div>
  )
}

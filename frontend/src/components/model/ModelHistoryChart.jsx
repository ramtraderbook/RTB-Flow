import { useEffect, useMemo, useRef, useState } from 'react'
import { formatNumber } from '../../utils/format'
import {
  dayTicksWithoutCollision,
  formatUtcDayMonth,
  formatUtcDateTime,
  isNum,
  niceTicks,
  parseUtcMs,
} from './modelFormat'

const M_LEFT = 54
const M_RIGHT = 14
const FALLBACK_WIDTH = 800

function chartDims(compact) {
  if (compact) {
    return { topPrice: 22, hPrice: 84, gap1: 24, hScore: 64, gap2: 24, hExp: 40, gapAxis: 12 }
  }
  return { topPrice: 24, hPrice: 170, gap1: 30, hScore: 130, gap2: 30, hExp: 80, gapAxis: 14 }
}

export default function ModelHistoryChart({
  hours,
  selectedIndex,
  onSelect,
  showScore: withScore = true,
  markers = [],
  label = 'Gráfico de los últimos 7 días',
  compact = false,
}) {
  const hostRef = useRef(null)
  const [width, setWidth] = useState(0)
  const list = Array.isArray(hours) ? hours : []
  const n = list.length

  useEffect(() => {
    const host = hostRef.current
    if (!host) return undefined
    const measure = () => {
      const rect = typeof host.getBoundingClientRect === 'function' ? host.getBoundingClientRect() : null
      const w = Math.floor((rect && rect.width) || host.clientWidth || 0)
      if (w > 0) setWidth((prev) => (prev === w ? prev : w))
    }
    measure()
    let observer = null
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(measure)
      observer.observe(host)
    }
    window.addEventListener('resize', measure)
    return () => {
      if (observer) observer.disconnect()
      window.removeEventListener('resize', measure)
    }
  }, [n])

  const chartWidth = width > 0 ? width : FALLBACK_WIDTH
  const plotWidth = Math.max(120, chartWidth - M_LEFT - M_RIGHT)

  const geom = useMemo(() => {
    if (n === 0) return null
    const dims = chartDims(compact)
    const prices = list.map((h) => h.price_close).filter((v) => isNum(v))
    const lows = list.map((h) => h.price_low).filter((v) => isNum(v))
    const highs = list.map((h) => h.price_high).filter((v) => isNum(v))
    const exposures = list.map((h) => h.target_exposure).filter((v) => isNum(v))
    const hasPrice = prices.length > 0
    const pLo = Math.min(...(lows.length ? lows : prices), ...prices)
    const pHi = Math.max(...(highs.length ? highs : prices), ...prices)
    const pPad = Math.max((pHi - pLo) * 0.06, pHi * 0.0005)
    const pMin = pLo - pPad
    const pMax = pHi + pPad
    const maxAbsExp = Math.max(0.05, ...exposures.map((v) => Math.abs(v)))
    const eMin = -maxAbsExp
    const eMax = maxAbsExp
    const topPrice = dims.topPrice
    const hPrice = dims.hPrice
    const topScore = withScore ? topPrice + hPrice + dims.gap1 : null
    const hScore = withScore ? dims.hScore : 0
    const topExp = (withScore ? topScore + hScore : topPrice + hPrice) + dims.gap2
    const hExp = dims.hExp
    const axisY = topExp + hExp + dims.gapAxis
    const H = axisY + 22
    const x = (i) => M_LEFT + (n === 1 ? plotWidth / 2 : (i / (n - 1)) * plotWidth)
    const yPrice = (v) => topPrice + ((pMax - v) / Math.max(pMax - pMin, 1e-9)) * hPrice
    const yScore = (v) => topScore + ((100 - v) / 100) * hScore
    const yExp = (v) => topExp + ((eMax - v) / Math.max(eMax - eMin, 1e-9)) * hExp
    return {
      hasPrice, pMin, pMax, topPrice, hPrice, topScore, hScore,
      topExp, hExp, axisY, H, x, yPrice, yScore, yExp, eMin, eMax,
    }
  }, [list, n, withScore, compact, plotWidth])

  if (n === 0 || !geom) {
    return (
      <div className="mp-empty-chart" data-testid="history-chart-empty">
        Sin datos de la ventana de 7 días
      </div>
    )
  }

  const sel = Math.max(0, Math.min(n - 1, selectedIndex ?? n - 1))
  const {
    hasPrice, topPrice, hPrice, topScore, hScore, topExp, hExp,
    axisY, H, x, yPrice, yScore, yExp,
  } = geom
  const showScore = withScore
  const plotRight = chartWidth - M_RIGHT

  const pricePoints = []
  list.forEach((h, i) => {
    if (isNum(h.price_close)) pricePoints.push([x(i), yPrice(h.price_close)])
  })
  const pricePath = pricePoints.map(([px, py], i) => `${i === 0 ? 'M' : 'L'}${px.toFixed(1)},${py.toFixed(1)}`).join(' ')

  const scorePoints = []
  if (showScore) {
    list.forEach((h, i) => {
      if (isNum(h.score_percentile) && h.score_status === 'ok') scorePoints.push([x(i), yScore(h.score_percentile)])
    })
  }
  const scorePath = scorePoints.map(([px, py], i) => `${i === 0 ? 'M' : 'L'}${px.toFixed(1)},${py.toFixed(1)}`).join(' ')

  const barW = Math.max(1.2, (plotWidth / Math.max(1, n)) * 0.74)
  const priceTicks = niceTicks(geom.pMin, geom.pMax, 4)
  const priceTickValues = priceTicks.length > 0
    ? priceTicks
    : [geom.pMin + (geom.pMax - geom.pMin) * 0.15, (geom.pMin + geom.pMax) / 2, geom.pMax - (geom.pMax - geom.pMin) * 0.15]
  const nowLabel = formatUtcDateTime(list[n - 1].hour_ts)
  const rawDayTicks = []
  list.forEach((h, i) => {
    const ms = parseUtcMs(h.hour_ts)
    if (ms !== null && new Date(ms).getUTCHours() === 0) rawDayTicks.push(i)
  })
  const dayTicks = dayTicksWithoutCollision({
    dayTicks: rawDayTicks,
    x,
    nowX: x(n - 1),
    nowLabel,
    labelFor: (i) => formatUtcDayMonth(list[i].hour_ts),
  })
  const firstMs = parseUtcMs(list[0]?.hour_ts)
  const lastMs = parseUtcMs(list[n - 1]?.hour_ts)
  const HOUR_MS = 3_600_000
  const eventX = (ms) => {
    if (ms === null || firstMs === null || lastMs === null) return null
    if (ms < firstMs || ms > lastMs + HOUR_MS) return null
    if (lastMs <= firstMs) return x(0)
    const frac = Math.max(0, Math.min(1, (ms - firstMs) / (lastMs - firstMs)))
    return M_LEFT + frac * plotWidth
  }
  const scoreTicks = compact ? [0, 20, 50, 80, 100] : [0, 20, 40, 50, 60, 80, 100]

  const recRuns = []
  let runStart = null
  list.forEach((h, i) => {
    if (h.isRecalculated) {
      if (runStart === null) runStart = i
    } else if (runStart !== null) {
      recRuns.push([runStart, i - 1])
      runStart = null
    }
  })
  if (runStart !== null) recRuns.push([runStart, n - 1])
  const recCount = list.filter((h) => h.isRecalculated).length

  const selectFromClientX = (clientX) => {
    const rect = hostRef.current?.getBoundingClientRect()
    if (!rect || rect.width === 0 || n <= 0) return
    const svgX = ((clientX - rect.left) / rect.width) * chartWidth
    const idx = Math.round(((svgX - M_LEFT) / plotWidth) * (n - 1))
    onSelect(Math.max(0, Math.min(n - 1, idx)))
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
    onSelect(Math.max(0, Math.min(n - 1, next)))
  }

  const selected = list[sel]
  const selectedExp = isNum(selected?.target_exposure) ? selected.target_exposure : null
  const titleOffset = compact ? 10 : 12
  const topOfPlots = topPrice
  const bottomOfPlots = topExp + hExp

  return (
    <div
      ref={hostRef}
      className="mp-chart-host"
      data-testid="history-chart"
      role="group"
      tabIndex={0}
      aria-label={`${label}. Usá las flechas izquierda y derecha para recorrer las horas; Inicio y Fin para los extremos.`}
      onPointerMove={(evt) => selectFromClientX(evt.clientX)}
      onPointerLeave={() => {
        if (typeof document !== 'undefined' && document.activeElement !== hostRef.current) onSelect(n - 1)
      }}
      onBlur={() => onSelect(n - 1)}
      onKeyDown={handleKeyDown}
    >
      <svg
        data-testid="history-chart-svg"
        data-compact={compact ? 'true' : 'false'}
        viewBox={`0 0 ${chartWidth} ${H}`}
        width={chartWidth}
        height={H}
        role="img"
        aria-hidden="true"
        focusable="false"
      >
        {recRuns.map(([a, b]) => {
          const xa = Math.max(M_LEFT, x(a) - barW / 2)
          const xb = Math.min(plotRight, x(b) + barW / 2)
          return (
            <line
              key={`rec-${a}-${b}`}
              data-testid="recalculated-range"
              className="mp-rec-line"
              x1={xa}
              x2={Math.max(xa + 1, xb)}
              y1={topOfPlots}
              y2={topOfPlots}
            />
          )
        })}
        {recCount > 0 && (
          <text
            data-testid="recalculated-range-label"
            className="mp-rec-label"
            x={plotRight}
            y={topPrice - titleOffset}
            textAnchor="end"
          >
            {recCount === 1 ? 'recalculada' : 'recalculadas'}
          </text>
        )}
        <text className="mp-chart-axis-title" x={M_LEFT} y={topPrice - titleOffset}>Precio · USD</text>
        {priceTickValues.map((v, i) => (
          <g key={`pt-${i}`}>
            <line className="mp-grid-line" x1={M_LEFT} x2={plotRight} y1={yPrice(v)} y2={yPrice(v)} />
            <text className="mp-chart-axis-text" x={M_LEFT - 6} y={yPrice(v) + 4} textAnchor="end">{formatNumber(v, 0)}</text>
          </g>
        ))}
        {hasPrice && <path className="mp-series-price" d={pricePath} />}
        {markers.map((m) => {
          const ms = parseUtcMs(m.ts)
          if (ms === null || !isNum(m.price)) return null
          const mx = eventX(ms)
          if (mx === null) return null
          const py = yPrice(m.price)
          if (!isNum(py)) return null
          return (
            <g key={`${m.label}-${m.ts}`} data-testid="chart-event-marker">
              <line data-testid="chart-event-line" className="mp-marker-line" x1={mx} x2={plotRight} y1={py} y2={py} stroke={m.color || 'var(--color-warning)'} />
              <circle cx={mx} cy={py} r={3.5} fill={m.color || 'var(--color-warning)'} stroke="var(--color-panel)" strokeWidth={1.2} />
            </g>
          )
        })}
        <circle cx={x(n - 1)} cy={isNum(list[n - 1]?.price_close) ? yPrice(list[n - 1].price_close) : topPrice} r={3} fill="var(--color-warning)" stroke="var(--color-panel)" strokeWidth={1.2} />

        {showScore && (
          <>
            <text className="mp-chart-axis-title" x={M_LEFT} y={topScore - titleOffset}>Puntaje · 0 a 100</text>
            <rect className="mp-zone-long" x={M_LEFT} y={yScore(100)} width={plotWidth} height={yScore(80) - yScore(100)} />
            <rect className="mp-zone-short" x={M_LEFT} y={yScore(20)} width={plotWidth} height={yScore(0) - yScore(20)} />
            {[40, 50, 60].map((v) => (
              <line key={`th-${v}`} className="mp-threshold" x1={M_LEFT} x2={plotRight} y1={yScore(v)} y2={yScore(v)} />
            ))}
            {scoreTicks.map((v) => (
              <text key={`st-${v}`} data-testid="score-tick-label" className="mp-chart-axis-text" x={M_LEFT - 6} y={yScore(v) + 4} textAnchor="end">{v}</text>
            ))}
            {scorePath && <path className="mp-series-score" d={scorePath} />}
            {list.map((h, i) => {
              if (h.score_status !== 'ok' || !isNum(h.score_percentile)) return null
              const ms = parseUtcMs(h.hour_ts)
              if (ms === null || new Date(ms).getUTCHours() % 4 !== 0) return null
              return <circle key={`dec-${h.hour_ts}-${i}`} cx={x(i)} cy={yScore(h.score_percentile)} r={1.8} fill="var(--color-tf-4h)" opacity={0.9} />
            })}
          </>
        )}

        <text className="mp-chart-axis-title" x={M_LEFT} y={topExp - titleOffset}>Posición · % del capital (corto abajo, largo arriba)</text>
        {[geom.eMax, 0, geom.eMin].map((v, i) => (
          <g key={`et-${i}`}>
            <line className="mp-grid-line" x1={M_LEFT} x2={plotRight} y1={yExp(v)} y2={yExp(v)} />
            <text className="mp-chart-axis-text" x={M_LEFT - 6} y={yExp(v) + 4} textAnchor="end">{formatNumber(v * 100, 0)}</text>
          </g>
        ))}
        {list.map((h, i) => {
          if (!isNum(h.target_exposure) || Math.abs(h.target_exposure) < 1e-12) return null
          const v = h.target_exposure
          const zeroY = yExp(0)
          const vy = yExp(v)
          const y = v < 0 ? zeroY : vy
          const height = Math.max(0.8, Math.abs(vy - zeroY))
          return (
            <rect
              key={`exp-${h.hour_ts}-${i}`}
              x={x(i) - barW / 2}
              y={y}
              width={barW}
              height={height}
              fill={v < 0 ? 'var(--color-negative)' : 'var(--color-positive)'}
              opacity={i === sel ? 1 : 0.78}
            />
          )
        })}

        <line className="mp-grid-line" x1={M_LEFT} x2={plotRight} y1={axisY} y2={axisY} />
        {dayTicks.map((i) => (
          <g key={`day-${i}`}>
            <line className="mp-grid-line" x1={x(i)} x2={x(i)} y1={axisY} y2={axisY + 4} />
            <text className="mp-chart-axis-text" x={x(i)} y={axisY + 16} textAnchor="middle">{formatUtcDayMonth(list[i].hour_ts)}</text>
          </g>
        ))}
        <text className="mp-chart-axis-text mp-chart-now-label" x={x(n - 1)} y={axisY + 16} textAnchor="end">{nowLabel}</text>

        <line className="mp-now-line" x1={x(n - 1)} x2={x(n - 1)} y1={topPrice} y2={bottomOfPlots} />
        <line className="mp-cross-v" x1={x(sel)} x2={x(sel)} y1={topPrice} y2={bottomOfPlots} />
        {isNum(selected?.price_close) && <circle className="mp-cross-dot" cx={x(sel)} cy={yPrice(selected.price_close)} r={4} />}
        {showScore && selected?.score_status === 'ok' && isNum(selected?.score_percentile) && (
          <circle className="mp-cross-dot" cx={x(sel)} cy={yScore(selected.score_percentile)} r={4} />
        )}
        {selectedExp !== null && Math.abs(selectedExp) > 1e-12 && (
          <circle className="mp-cross-dot" cx={x(sel)} cy={yExp(selectedExp)} r={3.5} />
        )}
      </svg>
    </div>
  )
}

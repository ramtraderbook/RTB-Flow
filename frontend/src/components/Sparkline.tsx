/**
 * Sparkline — mini gráfico de línea inline (SVG, sin dependencias).
 *
 * Dibuja la forma de una serie de números en un espacio chico, sin ejes ni
 * etiquetas. Color por tendencia: verde si sube, rojo si baja (o color fijo si
 * se pasa `color`). Si no hay suficientes datos, muestra un placeholder tenue.
 */

const UP = '#22c55e'
const DOWN = '#ef4444'
const FLAT = '#475569'

interface SparklineProps {
  data?: number[]
  width?: number
  height?: number
  color?: string
  strokeWidth?: number
}

export default function Sparkline({ data, width = 56, height = 16, color, strokeWidth = 1.25 }: SparklineProps) {
  const n = data?.length ?? 0

  if (n < 2) {
    return (
      <svg width={width} height={height} aria-hidden="true">
        <line x1="0" y1={height / 2} x2={width} y2={height / 2} stroke="var(--color-border-strong)" strokeWidth="1" strokeDasharray="2 2" opacity="0.5" />
      </svg>
    )
  }

  let min = Infinity
  let max = -Infinity
  for (const v of data as number[]) {
    if (v < min) min = v
    if (v > max) max = v
  }
  const range = max - min || 1
  const pad = 1.5
  const usableH = height - pad * 2

  const points = data
    .map((v, i) => {
      const x = (i / (n - 1)) * width
      const y = pad + (1 - (v - min) / range) * usableH
      return `${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')

  const trendColor = color ?? (data[n - 1] > data[0] ? UP : data[n - 1] < data[0] ? DOWN : FLAT)

  return (
    <svg width={width} height={height} aria-hidden="true" style={{ display: 'block' }}>
      <polyline points={points} fill="none" stroke={trendColor} strokeWidth={strokeWidth} strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  )
}

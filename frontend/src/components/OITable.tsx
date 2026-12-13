import useStore from '../hooks/useStore'
import useSparklineStore from '../stores/sparklineStore'
import Sparkline from './Sparkline'
import { formatNumber, formatTimeMs } from '../utils/format'
import InfoTooltip from './InfoTooltip'

const GREEN = '#22c55e'
const RED = '#ef4444'
const BLUE = '#3b82f6'
const YELLOW = '#f59e0b'
const GRAY = '#94a3b8'
const BORDER = 'var(--color-border)'
const BG = 'var(--color-panel)'
const BG_ALT = 'var(--color-panel-alt)' 

const TOOLTIP_OPEN_INTEREST = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      OPEN INTEREST — Contratos abiertos
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Mide cuánto posicionamiento abierto existe en el mercado. No es dirección por sí solo: se interpreta con precio.
    </div>
    <div style={{ display: 'grid', gap: 5, color: 'var(--color-text-secondary)', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: GREEN, fontWeight: 700 }}>OI sube + precio sube</span> = tendencia confirmada / nuevos longs.</div>
      <div><span style={{ color: RED, fontWeight: 700 }}>OI sube + precio baja</span> = presión short / riesgo de short squeeze.</div>
      <div><span style={{ color: YELLOW, fontWeight: 700 }}>OI baja + precio sube</span> = short covering; movimiento menos sostenible.</div>
      <div><span style={{ color: RED, fontWeight: 700 }}>OI baja + precio baja</span> = capitulación / cierre de posiciones.</div>
      <div><span style={{ color: BLUE, fontWeight: 700 }}>Percentil</span> = ubicación del OI actual vs su rango histórico.</div>
      <div><span style={{ color: YELLOW, fontWeight: 700 }}>Flush</span> = caída brusca de OI; suele acompañar liquidaciones.</div>
    </div>
  </div>
)

function TrendBadge({ trend }) {
  const config = {
    rising: { icon: '🔼', color: GREEN, label: 'Alcista' },
    falling: { icon: '🔽', color: RED, label: 'Bajista' },
    flat: { icon: '➡️', color: GRAY, label: 'Lateral' },
  }
  const { icon, color, label } = config[trend] || config.flat
  return (
    <span
      className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-semibold"
      style={{ backgroundColor: `${color}20`, color }}
    >
      <span>{icon}</span>
      <span>{label}</span>
    </span>
  )
}

function MiniBar({ value, min, max, color = BLUE }) {
  if (min === undefined || max === undefined || max <= min) {
    return <div className="h-1.5 rounded" style={{ backgroundColor: BORDER }} />
  }
  const pct = Math.max(0, Math.min(100, ((value - min) / (max - min)) * 100))
  return (
    <div className="h-1.5 rounded" style={{ backgroundColor: BORDER, position: 'relative', width: '100%' }}>
      <div
        className="h-1.5 rounded"
        style={{
          backgroundColor: color,
          width: `${pct}%`,
          transition: 'width 0.3s ease',
        }}
      />
    </div>
  )
}

function PercentileBar({ value }) {
  if (value === null || value === undefined) {
    return <span style={{ color: GRAY }}>—</span>
  }
  const color = value >= 70 ? GREEN : value <= 30 ? RED : BLUE
  return (
    <div className="flex items-center gap-2">
      <MiniBar value={value} min={0} max={100} color={color} />
      <span className="text-xs font-mono" style={{ color }}>
        {formatNumber(value, 1)}%
      </span>
    </div>
  )
}

function DivergencePanel({ divergence }) {
  const { type, signal, oi_change_pct, price_change_pct } = divergence

  const signalConfig = {
    SHORT_SQUEEZE_RISK: { color: '#f97316', bg: '#f9731620', label: '⚠️ Riesgo de Short Squeeze', desc: 'OI sube + Precio baja' },
    TREND_CONFIRM: { color: GREEN, bg: '#22c55e20', label: '✅ Tendencia confirmada', desc: 'OI y Precio suben juntos' },
    SHORT_COVERING: { color: YELLOW, bg: '#f59e0b20', label: '🔄 Short Covering', desc: 'OI baja + Precio sube (no sostenible)' },
    CAPITULATION: { color: RED, bg: '#ef444420', label: '💀 Capitulación', desc: 'OI y Precio bajan juntos' },
    NEUTRAL: { color: GRAY, bg: '#94a3b820', label: '— Sin divergencia', desc: 'Sin señal clara' },
  }

  const { color, bg, label, desc } = signalConfig[signal] || signalConfig.NEUTRAL

  const typeConfig = {
    OI_UP_PRICE_DOWN: 'OI↑ Precio↓',
    OI_UP_PRICE_UP: 'OI↑ Precio↑',
    OI_DOWN_PRICE_UP: 'OI↓ Precio↑',
    OI_DOWN_PRICE_DOWN: 'OI↓ Precio↓',
    NEUTRAL: 'Neutro',
  }

  return (
    <div
      className="rounded p-3"
      style={{ backgroundColor: bg, border: `1px solid ${color}40` }}
    >
      <div className="flex items-center gap-2 mb-1">
        <span className="text-xs font-semibold" style={{ color }}>{label}</span>
      </div>
      <div className="text-xs" style={{ color: GRAY }}>
        <span className="font-medium">{typeConfig[type] || 'Neutro'}</span>
        <span className="mx-1">·</span>
        <span>{desc}</span>
      </div>
      <div className="flex gap-4 mt-2 text-xs font-mono">
        <span style={{ color: oi_change_pct >= 0 ? GREEN : RED }}>
          OI: {oi_change_pct >= 0 ? '+' : ''}{formatNumber(oi_change_pct, 2)}%
        </span>
        <span style={{ color: price_change_pct >= 0 ? GREEN : RED }}>
          Precio: {price_change_pct >= 0 ? '+' : ''}{formatNumber(price_change_pct, 2)}%
        </span>
      </div>
    </div>
  )
}

function FlushPanel({ flush }) {
  const { detected, magnitude_pct, direction, window_minutes } = flush

  if (!detected) {
    return (
      <div className="flex items-center gap-2 py-2 px-3 rounded" style={{ backgroundColor: BG_ALT }}>
        <span style={{ color: GRAY }} className="text-xs">Sin flush detectado</span>
      </div>
    )
  }

  const directionConfig = {
    LONG_LIQUIDATION: { icon: '🔻', label: 'Liquidación de Longs', color: RED },
    SHORT_LIQUIDATION: { icon: '🔺', label: 'Liquidación de Shorts', color: GREEN },
  }

  const { icon, label, color } = directionConfig[direction] || { icon: '💥', label: 'Flush detectado', color: YELLOW }

  return (
    <div
      className="flex items-center gap-3 p-3 rounded"
      style={{ backgroundColor: `${color}15`, border: `1px solid ${color}40` }}
    >
      <span className="text-xl">{icon}</span>
      <div>
        <div className="text-sm font-semibold" style={{ color }}>
          {label}
        </div>
        <div className="text-xs font-mono" style={{ color: GRAY }}>
          Caída: -{formatNumber(magnitude_pct, 2)}% en {window_minutes}min
        </div>
      </div>
    </div>
  )
}

export default function OITable() {
  const oi = useStore((s) => s.oi)
  const oiSpark = useSparklineStore((s) => s.buffers.oi_value)

  // Colors for change values
  const changeColor = (val) => (val >= 0 ? GREEN : RED)
  const changePrefix = (val) => (val >= 0 ? '+' : '')

  // 24h range position
  const rangePosition = (() => {
    if (!oi.high_24h || !oi.low_24h || oi.high_24h <= oi.low_24h) return 50
    return Math.max(0, Math.min(100, ((oi.value - oi.low_24h) / (oi.high_24h - oi.low_24h)) * 100))
  })()

  return (
    <div className="rounded bg-panel border border-border">
      {/* Header */}
      <div className="px-4 py-2 flex items-center gap-2 border-b border-border">
        <div className="w-1 h-4 rounded" style={{ backgroundColor: YELLOW }} />
        <span className="text-sm font-semibold tracking-widest text-fg-dim">
          OPEN INTEREST
        </span>
        <span className="text-[10px]" style={{ color: GRAY }}>
          <InfoTooltip label="?" content={TOOLTIP_OPEN_INTEREST} align="left" />
        </span>
      </div>

      <div className="p-4 space-y-4">
        {/* Section 1: OI Overview */}
        <div>
          <div className="flex items-baseline gap-3 mb-2">
            <span className="text-base font-bold font-mono" style={{ color: 'var(--color-text)' }}>
              {formatNumber(oi.value, 2)}
            </span>
            <span className="text-xs" style={{ color: GRAY }}>BTC</span>
            {/* Sparkline de tendencia del OI (acumulado en vivo) */}
            <span className="ml-auto self-center" title="Tendencia OI (en vivo)">
              <Sparkline data={oiSpark} width={80} height={18} />
            </span>
          </div>

          {/* 24h Range Bar */}
          <div className="mb-1">
            <div className="flex justify-between text-xs mb-1" style={{ color: GRAY }}>
              <span>Mín 24h</span>
              <span>Rango 24h</span>
              <span>Máx 24h</span>
            </div>
            <div
              className="h-2 rounded relative overflow-hidden"
              style={{ backgroundColor: BG_ALT }}
            >
              {/* Range bar with position marker */}
              <div
                className="absolute top-0 h-full rounded"
                style={{
                  backgroundColor: `${BLUE}40`,
                  left: 0,
                  width: '100%',
                }}
              />
              <div
                className="absolute top-0 h-full w-1 rounded"
                style={{
                  backgroundColor: YELLOW,
                  left: `${rangePosition}%`,
                  transform: 'translateX(-50%)',
                  transition: 'left 0.3s ease',
                }}
              />
            </div>
            <div className="flex justify-between text-xs mt-1 font-mono">
              <span style={{ color: RED }}>{formatNumber(oi.low_24h, 2)}</span>
              <span style={{ color: BLUE }}>
                {oi.percentile_24h != null ? `${formatNumber(oi.percentile_24h, 0)}%` : '—'} (percentil)
              </span>
              <span style={{ color: GREEN }}>{formatNumber(oi.high_24h, 2)}</span>
            </div>
          </div>

          <div className="text-xs mt-1" style={{ color: GRAY }}>
            Actualizado: {oi.timestamp ? `${formatTimeMs(oi.timestamp)} UTC` : '—'}
          </div>
        </div>

        {/* Section 2: Changes & Trends */}
        <div
          className="rounded"
          style={{ backgroundColor: BG_ALT, border: `1px solid ${BORDER}` }}
        >
          <table className="w-full font-mono text-xs">
            <tbody>
              {[
                { label: 'Cambio 1H', value: oi.change_1h_pct, suffix: '%', isPct: true },
                { label: 'Cambio 4H', value: oi.change_4h_pct, suffix: '%', isPct: true },
                { label: 'Cambio 24H', value: oi.change_day_pct, suffix: '%', isPct: true },
                { label: 'Tendencia 1H', value: oi.trend_1h, isTrend: true },
                { label: 'Tendencia 4H', value: oi.trend_4h, isTrend: true },
                { label: 'Percentil 24H', value: oi.percentile_24h, isPercentile: true },
                { label: 'Percentil 7D', value: oi.percentile_week, isPercentile: true },
              ].map((row, i) => (
                <tr
                  key={row.label}
                  style={{
                    backgroundColor: i % 2 === 1 ? 'var(--color-row-alt)' : 'transparent',
                    borderBottom: i < 6 ? `1px solid ${BORDER}` : 'none',
                  }}
                >
                  <td className="px-3 py-2" style={{ color: GRAY, width: '45%' }}>
                    {row.label}
                  </td>
                  <td className="px-3 py-2">
                    {row.isTrend ? (
                      <TrendBadge trend={row.value || 'flat'} />
                    ) : row.isPercentile ? (
                      <PercentileBar value={row.value} />
                    ) : row.value !== null && row.value !== undefined ? (
                      <span
                        className="font-semibold"
                        style={{ color: row.isPct ? changeColor(row.value) : 'var(--color-text)' }}
                      >
                        {changePrefix(row.value)}{formatNumber(row.value, 2)}{row.suffix || ''}
                      </span>
                    ) : (
                      <span style={{ color: GRAY }}>—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* Section 3: Divergence Panel */}
        <div>
          <div className="text-xs font-semibold mb-2 uppercase tracking-wider" style={{ color: GRAY }}>
            Análisis de Divergencia
          </div>
          <DivergencePanel divergence={oi.divergence} />
        </div>

        {/* Section 4: Flush Detection */}
        <div>
          <div className="text-xs font-semibold mb-2 uppercase tracking-wider" style={{ color: GRAY }}>
            Detección de Flush
          </div>
          <FlushPanel flush={oi.flush} />
        </div>
      </div>
    </div>
  )
}

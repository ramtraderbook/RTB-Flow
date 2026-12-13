import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { formatNumber } from '../utils/format'
import InfoTooltip from './InfoTooltip'
import { pickByPrefix } from '../utils/selectors'

const GREEN = '#22c55e'
const RED = '#ef4444'
const BLUE = '#3b82f6'
const YELLOW = '#f59e0b'
const ORANGE = '#fb923c'
const PURPLE = '#a78bfa'
const GRAY = '#94a3b8'
const GRAY_DIM = 'var(--color-text-muted)'
const BORDER = 'var(--color-border)'
const BG_ROW = 'var(--color-border-row)' 

const PERIODS = [
  { key: 'daily', label: 'Hoy' },
  { key: 'weekly', label: 'Semana' },
  { key: 'monthly', label: 'Mes' },
  { key: 'quarterly', label: 'Trimestre' },
  { key: 'semiannual', label: 'Semestre' },
  { key: 'annual', label: 'Año' },
]

const TOOLTIP_PRICE_LEVELS = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      PRICE LEVELS — Soportes/resistencias por período
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Resume máximos/mínimos relevantes y qué tan cerca está el precio actual de cada zona.
    </div>
    <div style={{ display: 'grid', gap: 5, color: 'var(--color-text-secondary)', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: GREEN, fontWeight: 700 }}>Max</span> = resistencia del período actual.</div>
      <div><span style={{ color: RED, fontWeight: 700 }}>Min</span> = soporte del período actual.</div>
      <div><span style={{ color: ORANGE, fontWeight: 700 }}>Dist</span> = distancia porcentual desde el precio actual al nivel.</div>
      <div><span style={{ color: YELLOW, fontWeight: 700 }}>TAP</span> = precio tocando zona relevante; vigilar reacción.</div>
      <div><span style={{ color: GREEN, fontWeight: 700 }}>BREAK</span> = ruptura; buscar confirmación con volumen/order flow.</div>
      <div><span style={{ color: ORANGE, fontWeight: 700 }}>FALSE</span> = falsa ruptura; posible reversión.</div>
    </div>
  </div>
)

function fmt(val) {
  if (!val || val === 0) return '—'
  return formatNumber(val, 0)
}

/** Badge de señal de breakout */
function SignalBadge({ type, side }) {
  const configs = {
    tap: {
      high: { icon: '⬆', label: 'TAP', color: YELLOW, bg: '#f59e0b18' },
      low: { icon: '⬇', label: 'TAP', color: YELLOW, bg: '#f59e0b18' },
    },
    breakout: {
      high: { icon: '🔺', label: 'BREAK', color: GREEN, bg: '#22c55e18' },
      low: { icon: '🔻', label: 'BREAK', color: RED, bg: '#ef444418' },
    },
    breakout_false: {
      high: { icon: '✕', label: 'FALSE', color: ORANGE, bg: '#fb923c18' },
      low: { icon: '✕', label: 'FALSE', color: ORANGE, bg: '#fb923c18' },
    },
  }

  const cfg = configs[type]?.[side]
  if (!cfg) return null

  return (
    <span
      className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] font-bold tracking-wider"
      style={{ backgroundColor: cfg.bg, color: cfg.color, border: `1px solid ${cfg.color}30` }}
    >
      <span>{cfg.icon}</span>
      <span>{cfg.label}</span>
    </span>
  )
}

/** Barra visual de posición del precio en el rango */
function RangeBar({ price, high, low }) {
  if (!high || !low || high <= low || !price) return null
  const pct = Math.max(0, Math.min(100, ((price - low) / (high - low)) * 100))

  return (
    <div className="h-1 rounded" style={{ backgroundColor: BORDER, position: 'relative', width: '100%' }}>
      <div
        className="h-1 rounded"
        style={{
          background: `linear-gradient(90deg, ${RED}, ${YELLOW}, ${GREEN})`,
          width: `${pct}%`,
          transition: 'width 0.3s ease',
          minWidth: '2px',
        }}
      />
    </div>
  )
}

/** Indicador de distancia al nivel */
function DistanceBadge({ price, level, side }) {
  if (!price || !level || level <= 0) return <span style={{ color: GRAY_DIM }}>—</span>
  const dist = side === 'high' ? level - price : price - level
  const distPct = (dist / price) * 100
  const isClose = Math.abs(distPct) < 0.15 // dentro de 0.15%
  const isVeryClose = Math.abs(distPct) < 0.05

  let color = GRAY_DIM
  if (isVeryClose) color = YELLOW
  else if (isClose) color = ORANGE

  return (
    <span className="font-mono text-[10px]" style={{ color }}>
      {distPct >= 0 ? '+' : ''}{formatNumber(distPct, 2)}%
    </span>
  )
}

// Lee exclusivamente price_*: position_daily_pct, prev_high/low_{period},
// high/low_{period}(+_breakout/_breakout_false/_tap), range_{period}, high/low_daily.
// Prefijo 'price_' cubre 100%.
const PRICE_LEVELS_TABLE_PREFIXES = ['price_']

export default function PriceLevelsTable() {
  const general = useStore(useShallow((s) => pickByPrefix(s.indicators?.general || {}, PRICE_LEVELS_TABLE_PREFIXES)))
  const price = useStore((s) => s.price.last)
  const dailyPct = general['price_position_daily_pct']

  // Recopilar señales activas para el panel de alertas
  const activeSignals = []
  for (const { key, label } of PERIODS) {
    const prevH = general[`price_prev_high_${key}`]
    const prevL = general[`price_prev_low_${key}`]

    if (general[`price_high_${key}_breakout`]) {
      activeSignals.push({ period: label, type: 'breakout', side: 'high', level: prevH })
    }
    if (general[`price_low_${key}_breakout`]) {
      activeSignals.push({ period: label, type: 'breakout', side: 'low', level: prevL })
    }
    if (general[`price_high_${key}_breakout_false`]) {
      activeSignals.push({ period: label, type: 'breakout_false', side: 'high', level: prevH })
    }
    if (general[`price_low_${key}_breakout_false`]) {
      activeSignals.push({ period: label, type: 'breakout_false', side: 'low', level: prevL })
    }
    if (general[`price_high_${key}_tap`]) {
      activeSignals.push({ period: label, type: 'tap', side: 'high', level: prevH })
    }
    if (general[`price_low_${key}_tap`]) {
      activeSignals.push({ period: label, type: 'tap', side: 'low', level: prevL })
    }
  }

  return (
    <div className="rounded bg-panel-alt border border-border" style={{ height: '100%', width: '100%', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      {/* ── Header ───────────────────────────────────────────── */}
      <div className="px-4 py-2 flex items-center gap-2 justify-between border-b border-border">
        <div className="flex items-center gap-2">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: ORANGE }} />
          <span className="text-sm font-semibold tracking-widest text-fg-dim">
            PRICE LEVELS
          </span>
          <span className="text-[10px] text-fg-muted">
            <InfoTooltip label="?" content={TOOLTIP_PRICE_LEVELS} align="left" />
          </span>
        </div>
        <div className="flex items-center gap-3">
          {dailyPct != null && (
            <span className="text-xs text-fg-muted">
              Pos: <span style={{ color: YELLOW }}>{formatNumber(dailyPct, 1)}%</span>
            </span>
          )}
          {activeSignals.length > 0 && (
            <span
              className="text-[10px] font-bold px-2 py-0.5 rounded"
              style={{ backgroundColor: '#f59e0b20', color: YELLOW }}
            >
              {activeSignals.length} SIGNAL{activeSignals.length > 1 ? 'S' : ''}
            </span>
          )}
        </div>
      </div>

      {/* ── Tabla principal: Niveles actuales + Previous ──────── */}
      <div className="font-mono text-xs" style={{ flex: 1 }}>
        {/* Column headers */}
        <div
          className="grid px-3 py-1 font-semibold border-b border-border text-fg-muted"
          style={{
            gridTemplateColumns: '3fr 3.5fr 1.5fr 3.5fr 1.5fr 2.5fr',
          }}
        >
          <span>Periodo</span>
          <span className="text-right pr-1">Max</span>
          <span className="text-center">Dist</span>
          <span className="text-right pr-1">Min</span>
          <span className="text-center">Dist</span>
          <span className="text-right">Rango</span>
        </div>

        {PERIODS.map(({ key, label }) => {
          const high = general[`price_high_${key}`]
          const low = general[`price_low_${key}`]
          const range = general[`price_range_${key}`]
          const prevH = general[`price_prev_high_${key}`]
          const prevL = general[`price_prev_low_${key}`]
          const atHigh = price > 0 && high > 0 && Math.abs(price - high) < 100
          const atLow = price > 0 && low > 0 && Math.abs(price - low) < 100

          // Señales para esta fila
          const tapH = general[`price_high_${key}_tap`]
          const tapL = general[`price_low_${key}_tap`]
          const breakH = general[`price_high_${key}_breakout`]
          const breakL = general[`price_low_${key}_breakout`]
          const falseH = general[`price_high_${key}_breakout_false`]
          const falseL = general[`price_low_${key}_breakout_false`]

          const hasHighSignal = tapH || breakH || falseH
          const hasLowSignal = tapL || breakL || falseL

          return (
            <div key={key}>
              {/* Fila principal: Current period levels */}
              <div
                className="grid px-3 py-1 items-center"
                style={{
                  gridTemplateColumns: '3fr 3.5fr 1.5fr 3.5fr 1.5fr 2.5fr',
                  borderBottom: `1px solid ${BG_ROW}`,
                }}
              >
                <span style={{ color: 'var(--color-text-muted)' }}>{label}</span>
                <span className="text-right pr-1" style={{ color: atHigh ? YELLOW : GREEN }}>
                  {fmt(high)}
                </span>
                <span className="text-center">
                  <DistanceBadge price={price} level={high} side="high" />
                </span>
                <span className="text-right pr-1" style={{ color: atLow ? YELLOW : RED }}>
                  {fmt(low)}
                </span>
                <span className="text-center">
                  <DistanceBadge price={price} level={low} side="low" />
                </span>
                <span className="text-right" style={{ color: GRAY_DIM }}>{fmt(range)}</span>
              </div>

              {/* Sub-fila: Previous levels + señales (si existen) */}
              {(prevH > 0 || prevL > 0) && (
                <div
                  className="grid px-3 py-0.5 items-center"
                  style={{
                    gridTemplateColumns: '3fr 3.5fr 1.5fr 3.5fr 1.5fr 2.5fr',
                    borderBottom: `1px solid ${BG_ROW}`,
                    backgroundColor: 'var(--color-panel-alt)',
                  }}
                >
                  <span className="text-[10px]" style={{ color: 'var(--color-text-muted)' }}>prev</span>
                  <span className="text-right pr-1 flex items-center justify-end gap-1">
                    <span className="text-[10px]" style={{ color: 'var(--color-text-muted)' }}>
                      {prevH > 0 ? fmt(prevH) : '—'}
                    </span>
                    {hasHighSignal && (
                      <span className="flex gap-0.5">
                        {tapH && <SignalBadge type="tap" side="high" />}
                        {breakH && <SignalBadge type="breakout" side="high" />}
                        {falseH && <SignalBadge type="breakout_false" side="high" />}
                      </span>
                    )}
                  </span>
                  <span />
                  <span className="text-right pr-1 flex items-center justify-end gap-1">
                    <span className="text-[10px]" style={{ color: 'var(--color-text-muted)' }}>
                      {prevL > 0 ? fmt(prevL) : '—'}
                    </span>
                    {hasLowSignal && (
                      <span className="flex gap-0.5">
                        {tapL && <SignalBadge type="tap" side="low" />}
                        {breakL && <SignalBadge type="breakout" side="low" />}
                        {falseL && <SignalBadge type="breakout_false" side="low" />}
                      </span>
                    )}
                  </span>
                  <span />
                  <span />
                </div>
              )}
            </div>
          )
        })}

        {/* Range bar for daily position */}
        {dailyPct != null && (
          <div className="px-3 py-2">
            <div className="flex justify-between text-[10px] mb-1">
              <span style={{ color: RED }}>Low</span>
              <span style={{ color: GRAY_DIM }}>Posicion Diaria: {formatNumber(dailyPct, 1)}%</span>
              <span style={{ color: GREEN }}>High</span>
            </div>
            <RangeBar
              price={price}
              high={general['price_high_daily']}
              low={general['price_low_daily']}
            />
          </div>
        )}
      </div>

      {/* ── Panel de Señales Activas ────────────────────────── */}
      {activeSignals.length > 0 && (
        <div className="border-t border-border">
          <div className="px-3 py-1.5">
            <div className="text-[10px] font-semibold tracking-wider mb-1.5 text-fg-muted">
              BREAKOUT SIGNALS
            </div>
            <div className="flex flex-wrap gap-1.5">
              {activeSignals.map((sig, i) => {
                const sigType =
                  sig.type === 'breakout' ? (sig.side === 'high' ? 'BREAKOUT ↑' : 'BREAKOUT ↓') :
                  sig.type === 'breakout_false' ? 'FALSE BREAK' :
                  'TAP'
                const color =
                  sig.type === 'breakout' ? (sig.side === 'high' ? GREEN : RED) :
                  sig.type === 'breakout_false' ? ORANGE :
                  YELLOW

                return (
                  <div
                    key={i}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded text-[10px] font-mono"
                    style={{ backgroundColor: `${color}12`, border: `1px solid ${color}30`, color }}
                  >
                    <span className="font-bold">{sig.period}</span>
                    <span style={{ color: GRAY_DIM }}>|</span>
                    <span>{sig.side === 'high' ? 'MAX' : 'MIN'}</span>
                    <span style={{ color: GRAY_DIM }}>|</span>
                    <span className="font-bold">{sigType}</span>
                    {sig.level > 0 && (
                      <>
                        <span style={{ color: GRAY_DIM }}>@</span>
                        <span>{fmt(sig.level)}</span>
                      </>
                    )}
                  </div>
                )
              })}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

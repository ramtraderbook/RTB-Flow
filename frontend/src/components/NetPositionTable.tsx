import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { formatNumber } from '../utils/format'
import InfoTooltip from './InfoTooltip'
import { pickByPrefix } from '../utils/selectors'

const GREEN = '#22c55e'
const RED = '#ef4444'
const BLUE = '#3b82f6'
const YELLOW = '#f59e0b'
const GRAY = '#94a3b8'
const BORDER = 'var(--color-border)'
const BG_ALT = 'var(--color-panel-alt)' 

const TOOLTIP_TOP_TRADERS = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      TOP TRADERS L/S — Posicionamiento whale
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Mide el sesgo long/short de cuentas grandes. No es señal de entrada sola: se lee con precio, OI y order flow.
    </div>
    <div style={{ display: 'grid', gap: 5, color: 'var(--color-text-secondary)', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: GREEN, fontWeight: 700 }}>Longs &gt; Shorts</span> = whales más cargados al alza.</div>
      <div><span style={{ color: RED, fontWeight: 700 }}>Shorts &gt; Longs</span> = whales más cargados a la baja.</div>
      <div><span style={{ color: BLUE, fontWeight: 700 }}>Ratio L/S</span> resume relación long/short.</div>
      <div><span style={{ color: YELLOW, fontWeight: 700 }}>Percentil 7D extremo</span> = posicionamiento fuera de lo normal; puede anticipar squeeze o reversión.</div>
      <div><span style={{ color: GRAY, fontWeight: 700 }}>Divergencia</span> compara cambio del ratio contra movimiento del precio.</div>
    </div>
  </div>
)

function TrendBadge({ trend }) {
  const config = {
    rising: { icon: '🔼', color: GREEN, label: 'Comprando' },
    falling: { icon: '🔽', color: RED, label: 'Vendiendo' },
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

function DivergencePanel({ divergence }) {
  if (!divergence) return null
  const { signal, ratio_change, price_change_pct } = divergence

  const signalConfig = {
    WHALES_BUYING_DIP: { color: GREEN, bg: '#22c55e20', label: '✅ Whales Comprando Dip', desc: 'Precio baja + Whales acumulan Longs' },
    WHALES_SELLING_PUMP: { color: RED, bg: '#ef444420', label: '⚠️ Whales Vendiendo Pump', desc: 'Precio sube + Whales acumulan Shorts' },
    TREND_CONFIRM: { color: BLUE, bg: '#3b82f620', label: '🔄 Tendencia Confirmada', desc: 'Whales a favor del precio' },
    NEUTRAL: { color: GRAY, bg: '#94a3b820', label: '— Sin divergencia 4H', desc: 'Whales y precio sin desvío' },
  }

  const { color, bg, label, desc } = signalConfig[signal] || signalConfig.NEUTRAL

  return (
    <div
      className="rounded p-3 mt-2"
      style={{ backgroundColor: bg, border: `1px solid ${color}40` }}
    >
      <div className="flex items-center gap-2 mb-1">
        <span className="text-xs font-semibold" style={{ color }}>{label}</span>
      </div>
      <div className="text-xs mb-2 text-fg-dim">
        <span>{desc}</span>
      </div>
      <div className="flex gap-4 text-xs font-mono">
        <span style={{ color: ratio_change >= 0 ? GREEN : RED }}>
          Ratio L/S: {ratio_change >= 0 ? '+' : ''}{formatNumber(ratio_change, 3)}
        </span>
        <span style={{ color: price_change_pct >= 0 ? GREEN : RED }}>
          Precio: {price_change_pct >= 0 ? '+' : ''}{formatNumber(price_change_pct, 2)}%
        </span>
      </div>
    </div>
  )
}

// Lee exclusivamente net_*: ls_ratio, long_pct, short_pct, trend_1h/4h,
// percentile_7d, divergence. Prefijo 'net_' cubre 100%.
const NET_POSITION_TABLE_PREFIXES = ['net_']

export default function NetPositionTable() {
  const general = useStore(useShallow((s) => pickByPrefix(s.indicators?.general || {}, NET_POSITION_TABLE_PREFIXES)))

  const ratio = general['net_ls_ratio'] ?? null
  const longPct = general['net_long_pct'] ?? null
  const shortPct = general['net_short_pct'] ?? null
  const trend1h = general['net_trend_1h'] || 'flat'
  const trend4h = general['net_trend_4h'] || 'flat'
  const percentile7d = general['net_percentile_7d'] ?? null

  const isExtreme = percentile7d != null && (percentile7d >= 90 || percentile7d <= 10)

  return (
    <div className="rounded bg-panel border border-border">
      {/* Header */}
      <div className="px-4 py-2 flex items-center justify-between border-b border-border">
        <div className="flex items-center gap-2">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: '#38bdf8' }} />
          <span className="text-sm font-semibold tracking-widest text-fg-dim">
            TOP TRADERS L/S
          </span>
          <span className="text-[10px] text-fg-dim">
            <InfoTooltip label="?" content={TOOLTIP_TOP_TRADERS} align="left" />
          </span>
        </div>
        {isExtreme && (
          <span className="text-xs font-semibold px-2 py-0.5 rounded" style={{ backgroundColor: '#f59e0b20', color: YELLOW }}>
            ⚠ EXTREMO 7D
          </span>
        )}
      </div>

      <div className="p-4 space-y-4">
        {/* Section 1: Main Bar */}
        <div>
          <div className="flex justify-between items-baseline mb-1">
            <span className="text-xs font-semibold" style={{ color: GREEN }}>Longs: {longPct != null ? `${formatNumber(longPct, 1)}%` : '—'}</span>
            <span className="text-sm font-bold font-mono" style={{ color: 'var(--color-text)' }}>Ratio: {ratio != null ? formatNumber(ratio, 3) : '—'}</span>
            <span className="text-xs font-semibold" style={{ color: RED }}>Shorts: {shortPct != null ? `${formatNumber(shortPct, 1)}%` : '—'}</span>
          </div>

          {longPct != null && shortPct != null ? (
            <div className="h-3 rounded overflow-hidden flex w-full" style={{ backgroundColor: BORDER }}>
              <div style={{ width: `${longPct}%`, backgroundColor: GREEN, transition: 'width 0.3s ease' }} />
              <div style={{ width: `${shortPct}%`, backgroundColor: RED, transition: 'width 0.3s ease' }} />
            </div>
          ) : (
            <div className="h-3 rounded" style={{ backgroundColor: BORDER }} />
          )}
        </div>

        {/* Section 2: Trends */}
        <div className="grid grid-cols-2 gap-2">
          <div className="p-2 rounded flex justify-between items-center border border-border" style={{ backgroundColor: BG_ALT }}>
            <span className="text-xs text-fg-dim">Whales 1H</span>
            <TrendBadge trend={trend1h} />
          </div>
          <div className="p-2 rounded flex justify-between items-center border border-border" style={{ backgroundColor: BG_ALT }}>
            <span className="text-xs text-fg-dim">Whales 4H</span>
            <TrendBadge trend={trend4h} />
          </div>
        </div>

        {/* Section 3: Percentile */}
        <div>
          <div className="flex justify-between text-xs mb-1">
            <span className="text-fg-dim">Percentil Semanal (7D)</span>
            <span className="font-mono" style={{ color: isExtreme ? YELLOW : BLUE }}>
              {percentile7d != null ? `${formatNumber(percentile7d, 1)}%` : '—'}
            </span>
          </div>
          {percentile7d != null && (
            <MiniBar value={percentile7d} min={0} max={100} color={isExtreme ? YELLOW : BLUE} />
          )}
        </div>

        {/* Section 4: Divergence */}
        <div>
          <div className="text-xs font-semibold uppercase tracking-wider text-fg-dim">
            Comportamiento vs Precio (4H)
          </div>
          <DivergencePanel divergence={general['net_divergence']} />
        </div>
      </div>
    </div>
  )
}

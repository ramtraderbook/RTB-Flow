import { useState } from 'react'
import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { tfColor } from '../utils/colors'
import { useTfLink } from '../hooks/useTfLink'
import InfoTooltip from './InfoTooltip'
import { formatNumber } from '../utils/format'
import { pickByPrefix } from '../utils/selectors'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

// Lee exclusivamente trapped_{longs|shorts}_*_{tf} (active, count[+_pct], zones,
// severity, dominant, max_loss_pct). Prefijo 'trapped_' cubre 100%.
const TRAPPED_TABLE_PREFIXES = ['trapped_']

const TOOLTIP_TRAPPED = (
  <div>
    <div style={{ color: '#8b5cf6', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      TRADERS ATRAPADOS — Posiciones en pérdida
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Detecta zonas donde compradores o vendedores quedaron mal posicionados y pueden salir forzados.
    </div>
    <div style={{ display: 'grid', gap: 5, color: 'var(--color-text)', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: '#22c55e', fontWeight: 700 }}>LONGS atrapados</span> = compradores bajo presión; si pierden soporte pueden vender.</div>
      <div><span style={{ color: '#ef4444', fontWeight: 700 }}>SHORTS atrapados</span> = vendedores bajo presión; si rompe arriba pueden cubrir.</div>
      <div><span style={{ color: '#f59e0b', fontWeight: 700 }}>STRONG/EXTREME</span> = mayor riesgo de squeeze o flush.</div>
      <div><span style={{ color: '#94a3b8', fontWeight: 700 }}>Max Loss</span> = pérdida máxima estimada del grupo atrapado.</div>
      <div><span style={{ color: '#8b5cf6', fontWeight: 700 }}>Zonas</span> = niveles donde quedó atrapado el volumen.</div>
    </div>
  </div>
)

function fmtPrice(val) {
  if (val == null) return '—'
  return val.toLocaleString('es-AR', { minimumFractionDigits: 0, maximumFractionDigits: 0 })
}

function fmtBTC(val) {
  if (val == null) return '—'
  const abs = Math.abs(val)
  if (abs >= 1000) return `${formatNumber(val / 1000, 1)}K`
  return formatNumber(val, 2)
}

function fmtPct(val) {
  if (val === null || val === undefined) return '—'
  return `${formatNumber(val, 2)}%`
}

function fmtPctBadge(val) {
  if (val === null || val === undefined) return null
  let bg, color
  if (val >= 90) { bg = '#7f1d1d'; color = '#fca5a5' }
  else if (val >= 75) { bg = '#78350f'; color = '#fcd34d' }
  else if (val >= 50) { bg = '#164e63'; color = '#67e8f9' }
  else { bg = 'var(--color-surface-2)'; color = 'var(--color-text-secondary)' }
  return (
    <span
      className="inline-flex items-center justify-center rounded px-1.5 py-0.5 text-[10px] font-semibold font-mono"
      style={{ backgroundColor: bg, color, minWidth: 36 }}
    >
      P{Math.round(val)}
    </span>
  )
}

function severityBadge(severity) {
  if (!severity || severity === 'UNKNOWN') return null
  const map = {
    EXTREME: { bg: '#7f1d1d', color: '#fca5a5', border: '#ef4444' },
    STRONG:  { bg: '#78350f', color: '#fcd34d', border: '#f59e0b' },
    NORMAL:  { bg: 'var(--color-surface-2)', color: 'var(--color-text-secondary)', border: 'var(--color-border)' },
    WEAK:    { bg: 'var(--color-panel)', color: 'var(--color-text-muted)', border: 'var(--color-border-row)' },
  }
  const s = map[severity] || map.NORMAL
  return (
    <span
      className="inline-flex items-center rounded px-1.5 py-0.5 text-[10px] font-bold tracking-wide"
      style={{ backgroundColor: s.bg, color: s.color, border: `1px solid ${s.border}` }}
    >
      {severity}
    </span>
  )
}

function dominantBadge(dominant) {
  if (!dominant) return null
  if (dominant === 'LONGS') {
    return (
      <span
        className="inline-flex items-center rounded px-1.5 py-0.5 text-[10px] font-bold tracking-wide"
        style={{ backgroundColor: '#052e16', color: '#22c55e', border: '1px solid #16a34a' }}
      >
        LONGS
      </span>
    )
  }
  if (dominant === 'SHORTS') {
    return (
      <span
        className="inline-flex items-center rounded px-1.5 py-0.5 text-[10px] font-bold tracking-wide"
        style={{ backgroundColor: '#450a0a', color: '#ef4444', border: '1px solid #dc2626' }}
      >
        SHORTS
      </span>
    )
  }
  return (
    <span
      className="inline-flex items-center rounded px-1.5 py-0.5 text-[10px] font-semibold"
      style={{ backgroundColor: 'var(--color-surface-2)', color: 'var(--color-neutral)', border: '1px solid var(--color-border)' }}
    >
      BALANCED
    </span>
  )
}

function ZoneList({ zones, side }) {
  // side: 'longs' → green (support when forced exit), 'shorts' → red (resistance when forced exit)
  const isLongs = side === 'longs'
  const accent = isLongs ? '#22c55e' : '#ef4444'

  const sorted = [...(zones || [])].slice(0, 5)

  if (sorted.length === 0) {
    return (
      <div className="px-3 py-2 text-xs" style={{ color: 'var(--color-text-muted)' }}>Sin zonas</div>
    )
  }

  return (
    <div>
      {sorted.map((zone, i) => (
        <div
          key={i}
          className="grid px-3 py-1"
          style={{ gridTemplateColumns: '90px 65px 55px 55px', borderBottom: '1px solid var(--color-border-row)' }}
        >
          <span className="font-mono text-xs" style={{ color: accent }}>
            {fmtPrice(zone.level)}
          </span>
          <span className="text-right pr-2 font-mono text-xs" style={{ color: 'var(--color-text-secondary)' }}>
            {fmtBTC(zone.buy_vol + zone.sell_vol)}
          </span>
          <span className="text-right pr-2 text-xs" style={{ color: 'var(--color-text-secondary)' }}>
            {zone.bars_ago != null ? `${zone.bars_ago}b` : '—'}
          </span>
          <span className="text-right text-xs font-semibold" style={{ color: '#ef4444' }}>
            {fmtPct(zone.loss_pct)}
          </span>
        </div>
      ))}
    </div>
  )
}

export default function TrappedTradersTable() {
  const [activeTF, setActiveTF] = useState('5m')
  const of = useStore(useShallow((s) => pickByPrefix(s.indicators?.orderflow || {}, TRAPPED_TABLE_PREFIXES)))
  const { hoveredTf, rowProps } = useTfLink()

  // Read TF-specific indicators
  const longsActive    = of[`trapped_longs_active_${activeTF}`]
  const longsCount     = of[`trapped_longs_count_${activeTF}`] ?? 0
  const longsZones     = of[`trapped_longs_zones_${activeTF}`] || []
  const shortsActive   = of[`trapped_shorts_active_${activeTF}`]
  const shortsCount    = of[`trapped_shorts_count_${activeTF}`] ?? 0
  const shortsZones    = of[`trapped_shorts_zones_${activeTF}`] || []

  // New v2.0 indicators
  const longsPct       = of[`trapped_longs_count_pct_${activeTF}`]
  const shortsPct      = of[`trapped_shorts_count_pct_${activeTF}`]
  const severity       = of[`trapped_severity_${activeTF}`]
  const dominant       = of[`trapped_dominant_${activeTF}`]
  const maxLossPct     = of[`trapped_max_loss_pct_${activeTF}`] ?? 0

  const hasData = longsActive || shortsActive

  // Severity-based border
  const borderSeverity = severity === 'EXTREME' || severity === 'STRONG'
  const borderColor = borderSeverity
    ? (severity === 'EXTREME' ? '#ef4444' : '#f59e0b')
    : 'var(--color-border)'

  return (
    <div
      className="rounded bg-panel-alt"
      style={{ border: `1px solid ${borderColor}` }}
    >
      {/* Header */}
      <div className="px-4 py-2 flex items-center gap-2 flex-shrink-0 border-b border-border">
        <div className="w-1 h-4 rounded" style={{ backgroundColor: 'var(--color-primary)' }} />
        <span className="text-sm font-semibold tracking-widest text-fg-dim">
          TRADERS ATRAPADOS
        </span>
        <span className="text-[10px] text-fg-dim">
          <InfoTooltip label="?" content={TOOLTIP_TRAPPED} align="left" />
        </span>
      </div>

      {/* TF Selector */}
      <div className="flex items-center gap-1 px-3 py-1.5 border-b border-border">
        {TIMEFRAMES.map((tf) => (
          <button
            key={tf}
            onClick={() => setActiveTF(tf)}
            {...rowProps(tf)}
            className="px-2 py-0.5 rounded text-[11px] font-mono font-semibold transition-colors"
            style={{
              backgroundColor: activeTF === tf ? tfColor(tf) + '22' : 'transparent',
              color: activeTF === tf ? tfColor(tf) : 'var(--color-text-muted)',
              border: activeTF === tf ? `1px solid ${tfColor(tf)}55` : '1px solid transparent',
              // TF linking: si otra tabla resalta este TF, marcar el botón (sin pisar el activo).
              ...(hoveredTf === tf && activeTF !== tf
                ? { backgroundColor: tfColor(tf) + '14', color: tfColor(tf), border: `1px solid ${tfColor(tf)}33` }
                : {}),
            }}
          >
            {tf}
          </button>
        ))}
      </div>

      {!hasData ? (
        <div className="px-4 py-3 text-xs text-center text-fg-muted">
          Sin traders atrapados detectados
        </div>
      ) : (
        <>
          {/* Summary Section */}
          <div className="grid grid-cols-2 gap-x-4 gap-y-1 px-3 py-2 border-b border-border">
            {/* Longs summary */}
            <div className="flex items-center gap-2">
              <span className="text-[10px] uppercase tracking-wider" style={{ color: '#22c55e' }}>
                Longs
              </span>
              <span className="font-mono text-xs font-bold" style={{ color: '#22c55e' }}>
                {longsCount}
              </span>
              {fmtPctBadge(longsPct)}
            </div>

            {/* Shorts summary */}
            <div className="flex items-center gap-2">
              <span className="text-[10px] uppercase tracking-wider" style={{ color: '#ef4444' }}>
                Shorts
              </span>
              <span className="font-mono text-xs font-bold" style={{ color: '#ef4444' }}>
                {shortsCount}
              </span>
              {fmtPctBadge(shortsPct)}
            </div>

            {/* Severity */}
            <div className="flex items-center gap-2">
              <span className="text-[10px]" style={{ color: 'var(--color-text-muted)' }}>Severidad</span>
              {severityBadge(severity)}
            </div>

            {/* Dominant */}
            <div className="flex items-center gap-2">
              <span className="text-[10px]" style={{ color: 'var(--color-text-muted)' }}>Presión</span>
              {dominantBadge(dominant)}
            </div>
          </div>

          {/* Zone Lists */}
          <div className="font-mono text-xs">
            {/* Column headers */}
            <div
              className="grid px-3 py-1 border-b border-border text-fg-muted"
              style={{ gridTemplateColumns: '90px 65px 55px 55px', fontSize: '10px' }}
            >
              <span>Nivel ($)</span>
              <span className="text-right pr-2">Vol (BTC)</span>
              <span className="text-right pr-2">Barras</span>
              <span className="text-right">Pérdida%</span>
            </div>

            {/* Longs Atrapados */}
            <div
              className="px-3 py-1 text-xs font-semibold border-b border-border"
              style={{ color: '#22c55e', backgroundColor: '#0a1a10' }}
            >
              Longs Atrapados
            </div>
            <ZoneList zones={longsZones} side="longs" />

            {/* Shorts Atrapados */}
            <div
              className="px-3 py-1 text-xs font-semibold border-b border-border"
              style={{ color: '#ef4444', backgroundColor: '#1a0a0a' }}
            >
              Shorts Atrapados
            </div>
            <ZoneList zones={shortsZones} side="shorts" />
          </div>

          {/* Max loss footer */}
          {maxLossPct > 0 && (
            <div className="px-3 py-1.5 flex items-center justify-between border-t border-border">
              <span className="text-[10px]" style={{ color: 'var(--color-text-muted)' }}>Pérdida máx.</span>
              <span className="font-mono text-xs font-bold" style={{ color: '#ef4444' }}>
                {fmtPct(maxLossPct)}
              </span>
            </div>
          )}
        </>
      )}
    </div>
  )
}

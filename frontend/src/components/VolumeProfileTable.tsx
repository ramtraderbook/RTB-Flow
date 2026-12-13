import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { tfColor } from '../utils/colors'
import InfoTooltip from './InfoTooltip'
import { pickByPrefix } from '../utils/selectors'

/* --- Helpers de formato --- */

function fmtPrice(val) {
  if (val == null || isNaN(val)) return '—'
  return Number(val).toLocaleString('es-AR', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function fmtAge(val) {
  if (val == null) return '—'
  return `${val}d`
}

/* --- Colores --- */
const C = {
  green: '#22c55e',
  red: '#ef4444',
  yellow: '#f59e0b',
  purple: '#a78bfa',
  muted: 'var(--color-text-muted)',
  text: 'var(--color-text-secondary)',
  label: 'var(--color-text-secondary)',
  dimLabel: 'var(--color-text-muted)',
  border: 'var(--color-border)',
  borderDark: 'var(--color-border-row)',
  bgPanel: 'var(--color-panel)',
  bgHeader: 'var(--color-panel-alt)',
  bgAlert: 'rgba(245, 158, 11, 0.15)',
}

/* --- Definicion de timeframes --- */
const TRADE_TFS = [
  { key: '4h',  label: '4H' },
  { key: '1D',  label: '1D (Diario)' },
  { key: '1W',  label: '1W (Semanal)' },
]

const KLINE_TFS = [
  { key: '1M',  label: '1M (Mensual)' },
  { key: '6M',  label: '6M (Semestral)' },
  { key: '1Y',  label: '1Y (Anual)' },
]

const VP_GRID_COLUMNS = 'minmax(112px, 1.15fr) minmax(78px, 1fr) minmax(78px, 1fr) minmax(78px, 1fr) minmax(86px, 0.95fr) minmax(86px, 0.95fr) minmax(86px, 0.95fr)'

/* --- Tap keys por timeframe --- */
const TAP_KEYS = {
  vpoc: (tf) => `vpoc_${tf}_tap`,
  vah:  (tf) => `vah_${tf}_tap`,
  val:  (tf) => `val_${tf}_tap`,
}

const TOOLTIP_VOLUME_PROFILE = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      Volume Profile — Mapa de aceptación por volumen
    </div>
    <div style={{ color: C.label, marginBottom: 8, fontSize: '0.65rem' }}>
      Muestra dónde se negoció más volumen y dónde el precio fue aceptado o rechazado.
    </div>
    <div style={{ display: 'grid', gap: 5, color: C.text, fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: C.yellow, fontWeight: 700 }}>VPOC</span> = precio con más volumen; imán o pivote principal.</div>
      <div><span style={{ color: C.green, fontWeight: 700 }}>VAH</span> = borde superior del área de valor; posible resistencia/aceptación alcista.</div>
      <div><span style={{ color: C.red, fontWeight: 700 }}>VAL</span> = borde inferior del área de valor; posible soporte/aceptación bajista.</div>
      <div><span style={{ color: C.green, fontWeight: 700 }}>ABOVE</span> = precio por encima del nivel; nivel queda como soporte potencial.</div>
      <div><span style={{ color: C.red, fontWeight: 700 }}>BELOW</span> = precio por debajo del nivel; nivel queda como resistencia potencial.</div>
      <div><span style={{ color: C.yellow, fontWeight: 700 }}>Naked VPOC</span> = VPOC no revisitado; zona pendiente de retesteo.</div>
    </div>
  </div>
)

/* --- Animacion tap --- */
const tapStyle = `
@keyframes tapPulse {
  0%, 100% { opacity: 1; box-shadow: 0 0 8px rgba(245, 158, 11, 0.6); }
  50% { opacity: 0.6; box-shadow: 0 0 2px rgba(245, 158, 11, 0.3); }
}
`

function PositionBadge({ value }) {
  if (!value) return <span style={{ color: C.muted }}>—</span>
  const isAbove = value === 'ABOVE'
  return (
    <span
      className="text-center font-bold text-[10px]"
      style={{ color: isAbove ? C.green : C.red }}
    >
      {isAbove ? '↑ ABOVE' : '↓ BELOW'}
    </span>
  )
}

function TapAlertRow({ label, color, isActive }) {
  if (!isActive) return null
  return (
    <div
      className="px-3 py-1.5 flex items-center gap-2 border-t border-border"
      style={{
        backgroundColor: color === C.yellow ? C.bgAlert : 'rgba(167, 139, 250, 0.15)',
        animation: 'tapPulse 1.5s ease-in-out infinite',
      }}
    >
      <span style={{ color, fontSize: '10px', fontWeight: 700 }}>TAP</span>
      <span style={{ color: C.text, fontSize: '10px' }}>{label}</span>
    </div>
  )
}

// Lee vpoc_{tf}(+_tap/_position), vah_{tf}(+_tap/_position), val_{tf}(+_tap/_position),
// naked_vpoc_nearest, naked_vpocs_daily/weekly/monthly. 'naked_vpoc' (sin guion final)
// matchea tanto singular como plural. Prefijos cubren 100%.
const VOLUME_PROFILE_TABLE_PREFIXES = ['vpoc_', 'vah_', 'val_', 'naked_vpoc']

export default function VolumeProfileTable() {
  const general = useStore(useShallow((s) => pickByPrefix(s.indicators?.general || {}, VOLUME_PROFILE_TABLE_PREFIXES)))
  const PANEL_MIN_WIDTH = '640px'

  /* --- Recopilar taps activos --- */
  const activeTaps = []
  const allTfs = [...TRADE_TFS, ...KLINE_TFS]
  allTfs.forEach(({ key, label }) => {
    if (general[TAP_KEYS.vpoc(key)]) activeTaps.push({ key: `vpoc_${key}`, label: `VPOC ${label}`, color: C.yellow })
    if (general[TAP_KEYS.vah(key)])  activeTaps.push({ key: `vah_${key}`,  label: `VAH ${label}`,  color: C.green })
    if (general[TAP_KEYS.val(key)])  activeTaps.push({ key: `val_${key}`,  label: `VAL ${label}`,  color: C.red })
  })

  /* --- Naked VPOCs summary --- */
  const nearest = general['naked_vpoc_nearest']
  const dailyCount  = (general['naked_vpocs_daily']   || []).length
  const weeklyCount = (general['naked_vpocs_weekly']  || []).length
  const monthlyCount = (general['naked_vpocs_monthly'] || []).length

  const renderTfRow = ({ key, label }) => {
    const vpoc = general[`vpoc_${key}`]
    const vah  = general[`vah_${key}`]
    const val  = general[`val_${key}`]
    const vpocPos = general[`vpoc_${key}_position`]
    const vahPos  = general[`vah_${key}_position`]
    const valPos  = general[`val_${key}_position`]

    return (
      <div
        key={key}
        className="grid py-1.5 px-3 items-center"
        style={{
          gridTemplateColumns: VP_GRID_COLUMNS,
          borderBottom: `1px solid ${C.borderDark}`,
        }}
      >
        <span className="text-xs font-semibold" style={{ color: tfColor(key) }}>{label}</span>
        <span className="text-right font-mono" style={{ color: C.yellow, fontSize: '11px' }}>{fmtPrice(vpoc)}</span>
        <span className="text-right font-mono" style={{ color: C.green,  fontSize: '11px' }}>{fmtPrice(vah)}</span>
        <span className="text-right font-mono" style={{ color: C.red,    fontSize: '11px' }}>{fmtPrice(val)}</span>
        <PositionBadge value={vpocPos} />
        <PositionBadge value={vahPos} />
        <PositionBadge value={valPos} />
      </div>
    )
  }

  return (
    <div className="rounded bg-panel border border-border" style={{ height: '100%', width: '100%', display: 'flex', flexDirection: 'column', overflowX: 'auto', overflowY: 'hidden' }}>
      <div style={{ minWidth: PANEL_MIN_WIDTH, minHeight: '100%', display: 'flex', flexDirection: 'column' }}>
        <style>{tapStyle}</style>

        {/* Header */}
        <div className="px-4 py-2 flex items-center gap-2 border-b border-border">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: C.yellow }} />
          <span className="text-sm font-semibold tracking-widest text-fg-dim">Volume Profile</span>
          <span className="text-[10px] text-fg-muted">
            <InfoTooltip label="?" content={TOOLTIP_VOLUME_PROFILE} align="left" />
          </span>
        </div>

        {/* Section 1: VP Levels by Timeframe */}
        <div className="font-mono text-xs" style={{ flex: 1 }}>
          {/* Columnas */}
          <div
            className="grid px-3 py-1 tracking-widest border-b border-border text-fg-muted"
            style={{
              gridTemplateColumns: VP_GRID_COLUMNS,
              fontSize: '9px',
              fontWeight: 600,
            }}
          >
            <span>TF</span>
            <span className="text-right" style={{ color: C.yellow }}>VPOC</span>
            <span className="text-right" style={{ color: C.green }}>VAH</span>
            <span className="text-right" style={{ color: C.red }}>VAL</span>
            <span className="text-center">Pos. VPOC</span>
            <span className="text-center">Pos. VAH</span>
            <span className="text-center">Pos. VAL</span>
          </div>

          {/* Trade-based (4H, 1D, 1W) */}
          {TRADE_TFS.map(renderTfRow)}

          {/* Separador */}
          <div
            className="px-3 py-0.5 text-center tracking-widest border-b border-border bg-panel-alt text-fg-muted"
            style={{
              fontSize: '8px',
              fontWeight: 600,
              letterSpacing: '2px',
            }}
          >
            KLINE-BASED
          </div>

          {/* Kline-based (1M, 6M, 1Y) */}
          {KLINE_TFS.map(renderTfRow)}
        </div>

        {/* Section 2: Tap Alerts */}
        {activeTaps.length > 0 && (
          <div>
            {activeTaps.map((tap) => (
              <TapAlertRow key={tap.key} label={tap.label} color={tap.color} isActive={true} />
            ))}
          </div>
        )}

        {/* Section 3: Naked VPOCs Summary */}
        <div className="px-3 py-2 border-t border-border">
          <div className="text-[10px] font-semibold tracking-widest mb-1 text-fg-muted">
            NAKED VPOCs
          </div>

          {/* Nearest */}
          {nearest && (
            <div className="flex items-center gap-3 mb-1 text-[10px]">
              <span style={{ color: C.dimLabel }}>Más cercano:</span>
              <span className="font-mono" style={{ color: C.yellow }}>{fmtPrice(nearest.price)}</span>
              <span className="text-fg-dim">({nearest.timeframe})</span>
              <span style={{ color: C.dimLabel }}>{nearest.distance_usd != null && !isNaN(nearest.distance_usd) ? `$${Number(nearest.distance_usd).toLocaleString('es-AR')}` : ''}</span>
              <span style={{ color: C.dimLabel }}>{fmtAge(nearest.age_days)}</span>
            </div>
          )}

          {/* Counts */}
          <div className="flex gap-4 text-[10px]">
            <span className="text-fg-dim">Daily: <span style={{ color: C.yellow }}>{dailyCount}</span></span>
            <span className="text-fg-dim">Weekly: <span style={{ color: C.yellow }}>{weeklyCount}</span></span>
            <span className="text-fg-dim">Monthly: <span style={{ color: C.yellow }}>{monthlyCount}</span></span>
          </div>
        </div>
      </div>
    </div>
  )
}

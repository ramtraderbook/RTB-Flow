import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'

/* --- Helpers de formato --- */

function fmtPrice(val) {
  if (val == null) return '—'
  return val.toLocaleString('es-AR', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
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
  muted: '#475569',
  text: '#cbd5e1',
  label: '#94a3b8',
  dimLabel: '#64748b',
  border: '#1e293b',
  borderDark: '#0f172a',
  bgPanel: '#111827',
  bgHeader: '#0d1117',
  bgAlert: 'rgba(239, 68, 68, 0.15)',
}

/* --- Animacion tap --- */
const tapStyle = `
@keyframes tapPulse {
  0%, 100% { opacity: 1; box-shadow: 0 0 8px rgba(239, 68, 68, 0.6); }
  50% { opacity: 0.6; box-shadow: 0 0 2px rgba(239, 68, 68, 0.3); }
}
`

function TapAlertRow({ label, isActive }) {
  if (!isActive) return null
  return (
    <div
      className="px-3 py-1.5 flex items-center gap-2"
      style={{
        backgroundColor: C.bgAlert,
        borderTop: `1px solid ${C.border}`,
        animation: 'tapPulse 1.5s ease-in-out infinite',
      }}
    >
      <span style={{ color: C.red, fontSize: '10px', fontWeight: 700 }}>TAP</span>
      <span style={{ color: C.text, fontSize: '10px' }}>{label}</span>
    </div>
  )
}

function NakedVpocRow({ vpoc, price, categoryColor }) {
  const above = price > 0 && vpoc.price > price
  return (
    <div
      className="grid py-1.5 px-3 items-center"
      style={{
        gridTemplateColumns: '1fr 50px 60px 90px',
        borderBottom: `1px solid ${C.borderDark}`,
      }}
    >
      <span
        className="font-mono text-right"
        style={{ color: above ? C.green : C.red, fontSize: '11px' }}
      >
        {fmtPrice(vpoc.price)}
      </span>
      <span className="text-center" style={{ color: C.dimLabel, fontSize: '10px' }}>
        {vpoc.timeframe}
      </span>
      <span className="text-right font-mono" style={{ color: C.label, fontSize: '10px' }}>
        {fmtAge(vpoc.age_days)}
      </span>
      <span className="text-right" style={{ color: C.dimLabel, fontSize: '10px' }}>
        {vpoc.date_formed || '—'}
      </span>
    </div>
  )
}

function CategorySection({ title, vpocs, price, accentColor }) {
  if (!vpocs || vpocs.length === 0) return null

  return (
    <div>
      <div
        className="px-3 py-1 flex items-center gap-2"
        style={{ borderBottom: `1px solid ${C.border}` }}
      >
        <div className="w-1 h-3 rounded" style={{ backgroundColor: accentColor }} />
        <span className="text-[10px] font-semibold tracking-widest" style={{ color: C.label }}>
          {title}
        </span>
        <span className="text-[10px]" style={{ color: C.dimLabel }}>
          ({vpocs.length})
        </span>
      </div>
      {vpocs.map((vpoc, i) => (
        <NakedVpocRow key={i} vpoc={vpoc} price={price} categoryColor={accentColor} />
      ))}
    </div>
  )
}

export default function NakedVpocsTable() {
  const general = useStore(useShallow((s) => s.indicators?.general || {}))
  const price = useStore((s) => s.price.last) || 0

  const dailyVpocs   = general['naked_vpocs_daily']   || []
  const weeklyVpocs  = general['naked_vpocs_weekly']  || []
  const monthlyVpocs = general['naked_vpocs_monthly'] || []

  const nearest = general['naked_vpoc_nearest']

  const dailyTap   = general['naked_vpoc_daily_tap']
  const weeklyTap  = general['naked_vpoc_weekly_tap']
  const monthlyTap = general['naked_vpoc_monthly_tap']

  const hasAnyVpocs = dailyVpocs.length + weeklyVpocs.length + monthlyVpocs.length > 0
  const hasAnyTap = dailyTap || weeklyTap || monthlyTap

  if (!hasAnyVpocs) {
    return (
      <div className="rounded" style={{ backgroundColor: C.bgPanel, border: `1px solid ${C.border}` }}>
        <style>{tapStyle}</style>
        <div className="px-4 py-2 flex items-center gap-2" style={{ borderBottom: `1px solid ${C.border}` }}>
          <div className="w-1 h-4 rounded" style={{ backgroundColor: C.red }} />
          <span className="text-sm font-semibold tracking-widest" style={{ color: C.label }}>Naked VPOCs</span>
        </div>
        <div className="px-4 py-3 text-xs" style={{ color: C.muted }}>Sin VPOCs naked activos</div>
      </div>
    )
  }

  return (
    <div className="rounded" style={{ backgroundColor: C.bgPanel, border: `1px solid ${C.border}` }}>
      <style>{tapStyle}</style>

      {/* Header */}
      <div className="px-4 py-2 flex items-center gap-2 justify-between" style={{ borderBottom: `1px solid ${C.border}` }}>
        <div className="flex items-center gap-2">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: C.red }} />
          <span className="text-sm font-semibold tracking-widest" style={{ color: C.label }}>Naked VPOCs</span>
        </div>
        <span className="text-xs" style={{ color: C.dimLabel }}>
          {dailyVpocs.length + weeklyVpocs.length + monthlyVpocs.length} activos
        </span>
      </div>

      {/* Tap Alerts */}
      <TapAlertRow label="NAKED VPOC Diario"   isActive={!!dailyTap} />
      <TapAlertRow label="NAKED VPOC Semanal"  isActive={!!weeklyTap} />
      <TapAlertRow label="NAKED VPOC Mensual"  isActive={!!monthlyTap} />

      {/* Nearest */}
      {nearest && (
        <div
          className="px-3 py-1.5 flex items-center gap-3"
          style={{ backgroundColor: C.bgHeader, borderBottom: `1px solid ${C.border}` }}
        >
          <span className="text-[10px]" style={{ color: C.dimLabel }}>Más cercano:</span>
          <span className="font-mono font-bold" style={{ color: C.yellow, fontSize: '11px' }}>
            {fmtPrice(nearest.price)}
          </span>
          <span className="text-[10px]" style={{ color: C.label }}>({nearest.timeframe})</span>
          <span className="text-[10px]" style={{ color: C.dimLabel }}>
            {nearest.distance_usd != null ? `$${nearest.distance_usd.toLocaleString('es-AR')}` : ''}
          </span>
          <span className="text-[10px]" style={{ color: C.dimLabel }}>{fmtAge(nearest.age_days)}</span>
        </div>
      )}

      {/* Columnas header */}
      <div
        className="grid px-3 py-1 tracking-widest"
        style={{
          gridTemplateColumns: '1fr 50px 60px 90px',
          borderBottom: `1px solid ${C.border}`,
          color: C.muted,
          fontSize: '9px',
          fontWeight: 600,
        }}
      >
        <span className="text-right">Precio</span>
        <span className="text-center">TF</span>
        <span className="text-right">Edad</span>
        <span className="text-right">Formado</span>
      </div>

      {/* Categories */}
      <CategorySection title="DAILY"   vpocs={dailyVpocs}   price={price} accentColor={C.yellow} />
      <CategorySection title="WEEKLY"  vpocs={weeklyVpocs}  price={price} accentColor={C.green} />
      <CategorySection title="MONTHLY" vpocs={monthlyVpocs} price={price} accentColor={C.purple} />
    </div>
  )
}

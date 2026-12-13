import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import InfoTooltip from './InfoTooltip'
import { formatNumber } from '../utils/format'
import { pickByPrefix } from '../utils/selectors'

/* --- Helpers de formato --- */

function fmtPrice(val) {
  if (val == null) return '—'
  return formatNumber(val, 1)
}

function fmtPct(val) {
  if (val == null) return '—'
  const sign = val >= 0 ? '+' : ''
  return `${sign}${formatNumber(val, 2)}%`
}

/* --- Definicion de periods --- */

const PERIODS = [
  { key: 'session',    label: 'Sesion',     vwap: 'vwap_session',     dev: 'price_vs_vwap_session_pct', pos: 'vwap_session_position',     sd: 'vwap_session' },
  { key: 'weekly',     label: 'Semanal',    vwap: 'vwap_weekly',      dev: 'vwap_weekly_dev',           pos: 'vwap_weekly_position',      sd: 'vwap_weekly' },
  { key: 'monthly',    label: 'Mensual',    vwap: 'vwap_monthly',     dev: 'vwap_monthly_dev',          pos: 'vwap_monthly_position',     sd: 'vwap_monthly' },
  { key: 'semiannual', label: 'Semestral',  vwap: 'vwap_semiannual',  dev: 'vwap_semiannual_dev',       pos: 'vwap_semiannual_position',  sd: 'vwap_semiannual' },
  { key: 'annual',     label: 'Anual',      vwap: 'vwap_annual',      dev: 'vwap_annual_dev',           pos: 'vwap_annual_position',      sd: 'vwap_annual' },
]

/* --- Tap keys por period --- */
const TAP_KEYS = {
  vwap:        (p) => `vwap_${p}_tap`,
  sd1Upper:   (p) => `vwap_${p}_1sd_upper_tap`,
  sd1Lower:   (p) => `vwap_${p}_1sd_lower_tap`,
  sd2Upper:   (p) => `vwap_${p}_2sd_upper_tap`,
  sd2Lower:   (p) => `vwap_${p}_2sd_lower_tap`,
}

/* --- Colores --- */
const C = {
  green: '#22c55e',
  red: '#ef4444',
  purple: '#a78bfa',
  yellow: '#f59e0b',
  muted: 'var(--color-text-muted)',
  text: 'var(--color-text-secondary)',
  label: 'var(--color-text-secondary)',
  dimLabel: 'var(--color-text-muted)',
  border: 'var(--color-border)',
  borderDark: 'var(--color-border-row)',
  bgPanel: 'var(--color-panel)',
  bgHeader: 'var(--color-panel-alt)',
  bgAlert: 'rgba(167, 139, 250, 0.15)',
}

const TOOLTIP_VWAP = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      VWAP — Precio promedio ponderado por volumen
    </div>
    <div style={{ color: C.label, marginBottom: 8, fontSize: '0.65rem' }}>
      Marca el precio justo del flujo negociado para cada período.
    </div>
    <div style={{ display: 'grid', gap: 5, color: C.text, fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: C.green, fontWeight: 700 }}>ABOVE</span> = precio sobre VWAP; sesgo comprador si confirma con Delta/CVD.</div>
      <div><span style={{ color: C.red, fontWeight: 700 }}>BELOW</span> = precio bajo VWAP; sesgo vendedor si confirma con flujo.</div>
      <div><span style={{ color: C.purple, fontWeight: 700 }}>Desv%</span> = distancia del precio al VWAP.</div>
      <div><span style={{ color: C.yellow, fontWeight: 700 }}>±1 SD</span> = zona normal de extensión/reversión intradía.</div>
      <div><span style={{ color: C.red, fontWeight: 700 }}>±2 SD</span> = extensión fuerte; no perseguir sin confirmación.</div>
      <div><span style={{ color: C.purple, fontWeight: 700 }}>TAP</span> = toque de VWAP/banda; mirar reacción, absorción y CVD.</div>
    </div>
  </div>
)

/* --- Animacion tap --- */
const tapStyle = `
@keyframes tapPulse {
  0%, 100% { opacity: 1; box-shadow: 0 0 8px rgba(167, 139, 250, 0.6); }
  50% { opacity: 0.6; box-shadow: 0 0 2px rgba(167, 139, 250, 0.3); }
}
`

function TapBadge({ label, color, isActive }) {
  if (!isActive) return null
  return (
    <span
      className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[9px] font-bold mr-1 mb-1"
      style={{
        backgroundColor: 'rgba(167, 139, 250, 0.2)',
        color: color || C.purple,
        border: `1px solid ${color || C.purple}`,
        animation: 'tapPulse 1.5s ease-in-out infinite',
      }}
    >
      TAP {label}
    </span>
  )
}

// Lee vwap_{period}(+_tap/_dev/_position/_1sd_upper/_lower/_2sd_upper/_lower[+_tap])
// y la excepción price_vs_vwap_session_pct (dev del period 'session'). Ambos
// prefijos cubren el 100% de PERIODS/TAP_KEYS.
const VWAP_MULTI_TABLE_PREFIXES = ['vwap_', 'price_vs_vwap_']

export default function VwapMultiTable() {
  const general = useStore(useShallow((s) => pickByPrefix(s.indicators?.general || {}, VWAP_MULTI_TABLE_PREFIXES)))

  /* --- Recopilar taps activos por period --- */
  const periodTaps = PERIODS.map((p) => {
    const taps = []
    if (general[TAP_KEYS.vwap(p.key)])      taps.push({ key: `vwap_${p.key}`,       label: `VWAP ${p.label}`,           color: C.purple })
    if (general[TAP_KEYS.sd1Upper(p.key)]) taps.push({ key: `sd1u_${p.key}`,        label: `${p.label} +1SD`,           color: C.yellow })
    if (general[TAP_KEYS.sd1Lower(p.key)]) taps.push({ key: `sd1l_${p.key}`,        label: `${p.label} -1SD`,           color: C.yellow })
    if (general[TAP_KEYS.sd2Upper(p.key)]) taps.push({ key: `sd2u_${p.key}`,        label: `${p.label} +2SD`,           color: C.red })
    if (general[TAP_KEYS.sd2Lower(p.key)]) taps.push({ key: `sd2l_${p.key}`,        label: `${p.label} -2SD`,           color: C.red })
    return { period: p.key, label: p.label, taps }
  })

  const hasAnyTap = periodTaps.some((pt) => pt.taps.length > 0)

  return (
    <div className="rounded bg-panel border border-border" style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      <style>{tapStyle}</style>

      {/* Header */}
      <div className="px-4 py-2 flex items-center gap-2 border-b border-border">
        <div className="w-1 h-4 rounded" style={{ backgroundColor: C.purple }} />
        <span className="text-sm font-semibold tracking-widest text-fg-dim">VWAP</span>
        <span className="text-[10px] text-fg-muted">
          <InfoTooltip label="?" content={TOOLTIP_VWAP} align="left" />
        </span>
      </div>

      <div className="font-mono text-xs" style={{ flex: 1 }}>
        {/* Columnas header */}
        <div
          className="grid px-3 py-1 tracking-widest border-b border-border text-fg-muted"
          style={{
            gridTemplateColumns: '70px 110px 70px 110px 1fr 1fr',
            gap: '6px',
            fontSize: '9px',
            fontWeight: 600,
          }}
        >
          <span>Periodo</span>
          <span className="text-right">VWAP</span>
          <span className="text-center">Pos.</span>
          <span className="text-right" style={{ paddingRight: '36px' }}>Desv%</span>
          <span className="text-center" style={{ color: C.purple, paddingRight: '36px' }}>+/- 1 SD</span>
          <span className="text-center" style={{ color: C.yellow }}>+/- 2 SD</span>
        </div>

        {/* Filas */}
        {PERIODS.map((p, i) => {
          const vwap = general[p.vwap] ?? null
          const dev  = general[p.dev] ?? null
          const pos  = general[p.pos] ?? null

          const sd1U = general[`${p.sd}_1sd_upper`] ?? null
          const sd1L = general[`${p.sd}_1sd_lower`] ?? null
          const sd2U = general[`${p.sd}_2sd_upper`] ?? null
          const sd2L = general[`${p.sd}_2sd_lower`] ?? null

          const isAbove = pos === 'ABOVE'
          const posColor = pos ? (isAbove ? C.green : C.red) : C.muted
          const devColor = dev != null ? (dev >= 0 ? C.green : C.red) : C.muted
          const posArrow = pos === 'ABOVE' ? '↑' : pos === 'BELOW' ? '↓' : ''

          // Separador antes de Semanal (multi-periodo)
          const showSeparator = p.key === 'weekly'

          return (
            <div key={p.key}>
              {showSeparator && (
                <div
                  className="px-3 py-0.5 text-center tracking-widest border-b border-border bg-panel-alt text-fg-muted"
                  style={{
                    fontSize: '8px',
                    fontWeight: 600,
                    letterSpacing: '2px',
                  }}
                >
                  MULTI-PERIODO
                </div>
              )}

              <div
                className="grid px-3 py-1.5 items-center"
                style={{
                  gridTemplateColumns: '70px 110px 70px 110px 1fr 1fr',
                  gap: '6px',
                  borderBottom: `1px solid ${C.borderDark}`,
                  backgroundColor: i % 2 === 0 ? 'transparent' : 'var(--color-row-alt)',
                }}
              >
                {/* Periodo */}
                <span className="font-semibold text-fg-dim" style={{ fontSize: '11px' }}>
                  {p.label}
                </span>

                {/* VWAP */}
                <span className="text-right" style={{ color: vwap ? C.purple : C.muted, fontSize: '12px' }}>
                  {vwap ? fmtPrice(vwap) : '—'}
                </span>

                {/* Posicion */}
                <span className="text-center font-semibold" style={{ color: posColor, fontSize: '10px' }}>
                  {pos ? `${posArrow} ${pos}` : '—'}
                </span>

                {/* Desviacion */}
                <span className="text-right font-semibold" style={{ color: devColor, fontSize: '11px', paddingRight: '36px' }}>
                  {dev != null ? fmtPct(dev) : '—'}
                </span>

                {/* 1 SD: upper / lower */}
                <div className="flex items-center justify-center gap-1" style={{ fontSize: '10px', paddingRight: '36px' }}>
                  <span style={{ color: C.text }}>{fmtPrice(sd1U)}</span>
                  <span style={{ color: C.borderDark }}>/</span>
                  <span style={{ color: C.text }}>{fmtPrice(sd1L)}</span>
                </div>

                {/* 2 SD: upper / lower */}
                <div className="flex items-center justify-center gap-1" style={{ fontSize: '10px' }}>
                  <span style={{ color: C.text }}>{fmtPrice(sd2U)}</span>
                  <span style={{ color: C.borderDark }}>/</span>
                  <span style={{ color: C.text }}>{fmtPrice(sd2L)}</span>
                </div>
              </div>
            </div>
          )
        })}
      </div>

      {/* Section: Tap Alerts */}
      {hasAnyTap && (
        <div
          className="px-3 py-2 border-t border-border"
          style={{
            backgroundColor: C.bgAlert,
            animation: 'tapPulse 1.5s ease-in-out infinite',
          }}
        >
          <div className="text-[9px] font-semibold tracking-widest mb-1.5" style={{ color: C.purple }}>
            TAP ACTIVOS
          </div>
          <div className="flex flex-wrap">
            {periodTaps.map((pt) =>
              pt.taps.map((tap) => (
                <TapBadge key={tap.key} label={tap.label} color={tap.color} isActive={true} />
              ))
            )}
          </div>
        </div>
      )}
    </div>
  )
}

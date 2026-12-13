import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { tfColor, TF_ROLE_COLORS } from '../utils/colors'
import { useTfLink, tfHighlight } from '../hooks/useTfLink'
import useSparklineStore from '../stores/sparklineStore'
import Sparkline from './Sparkline'
import InfoTooltip from './InfoTooltip'
import { formatNumber } from '../utils/format'
import { pickByPrefix } from '../utils/selectors'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

// Lee delta_{tf}, delta_current_{tf}, delta_accum_24bars_{tf}(+_n), delta_ratio_24bars_{tf},
// delta_strength_{tf}, delta_dominance_{tf}, delta_buy_volume_{tf}, delta_sell_volume_{tf}.
// Prefijo 'delta_' cubre el 100% de las claves accedidas.
const DELTA_TABLE_PREFIXES = ['delta_']

const TOOLTIP_DELTA = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      DELTA ORDER FLOW — Presión compradora vs vendedora por TF
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Delta = volumen comprador agresivo − volumen vendedor agresivo. Positivo = compradores empujan; negativo = vendedores empujan.
    </div>
    <div style={{ display: 'grid', gap: 5, color: 'var(--color-text)', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: 'var(--color-text)', fontWeight: 700 }}>Delta</span> = delta de la última barra cerrada del TF.</div>
      <div><span style={{ color: 'var(--color-text)', fontWeight: 700 }}>D.Actual</span> = delta de la barra en curso (en vivo).</div>
      <div><span style={{ color: 'var(--color-text)', fontWeight: 700 }}>Acum Ventana</span> = suma del delta en la ventana operativa del TF (5m=8h, 15m=16h, 1h=1d, 4h=7d, 1D=1m). En naranja cuando aún está cargando historial.</div>
      <div><span style={{ color: 'var(--color-text)', fontWeight: 700 }}>Ratio</span> = delta / volumen total de la ventana. Mide qué tan unilateral es el flujo.</div>
      <div><span style={{ color: 'var(--color-text)', fontWeight: 700 }}>Fuerza%</span> = magnitud del desequilibrio normalizado.</div>
      <div><span style={{ color: '#22c55e', fontWeight: 700 }}>BUYERS</span> / <span style={{ color: '#ef4444', fontWeight: 700 }}>SELLERS</span> = lado dominante según delta acumulado.</div>
      <div style={{ color: 'var(--color-text-secondary)', marginTop: 4 }}>Sub-fila inferior: ventana del TF, volúmenes B/S y progreso de carga del historial.</div>
    </div>
  </div>
)

// Horizonte operativo por TF — refleja DELTA_ACCUM_BARS_BY_TF del backend
const ACCUM_WINDOW = {
  '5m':  { bars: 96,  label: '8h',  role: 'Scalping' },
  '15m': { bars: 64,  label: '16h', role: 'Intradía' },
  '1h':  { bars: 24,  label: '1d',  role: 'Intradía-L' },
  '4h':  { bars: 42,  label: '7d',  role: 'Contexto/IA' },
  '1D':  { bars: 30,  label: '1m',  role: 'Macro/IA' },
}

// Colores por timeframe para la badge — definidos en utils/colors.js
const ROLE_COLORS = TF_ROLE_COLORS
const DELTA_GRID_COLUMNS = 'minmax(64px, 1.1fr) minmax(72px, 1fr) minmax(72px, 1fr) minmax(96px, 1.15fr) 60px minmax(64px, 0.9fr) minmax(64px, 0.9fr) minmax(88px, 1fr)'

function fmtBTC(val) {
  if (val === null || val === undefined) return '—'
  const abs = Math.abs(val)
  if (abs >= 1000) return `${formatNumber(val / 1000, 1)}K`
  if (abs >= 100)  return formatNumber(val, 1)
  return formatNumber(val, 2)
}

function fmtDelta(val) {
  if (val === null || val === undefined) return '—'
  const sign = val > 0 ? '+' : ''
  return `${sign}${fmtBTC(val)}`
}

function fmtPct(val) {
  if (val === null || val === undefined) return '—'
  return `${formatNumber(val * 100, 1)}%`
}

function fmtStrength(val) {
  if (val === null || val === undefined) return '—'
  return `${formatNumber(val, 1)}%`
}

function deltaColor(val) {
  if (val === null || val === undefined) return 'var(--color-text-muted)'
  if (val > 0) return '#22c55e'
  if (val < 0) return '#ef4444'
  return 'var(--color-neutral)'
}

function deltaRatioColor(val) {
  if (val === null || val === undefined) return 'var(--color-text-muted)'
  // ratio viene como delta/vol_total: positivo = comprador, negativo = vendedor
  if (val > 0.02)  return '#22c55e'
  if (val < -0.02) return '#ef4444'
  return 'var(--color-neutral)'
}

function domBadge(dom) {
  if (!dom) return { text: '—', color: 'var(--color-text-muted)', bg: 'transparent' }
  if (dom === 'BUYERS')  return { text: 'BUYERS',  color: '#22c55e', bg: 'rgba(34,197,94,0.1)' }
  if (dom === 'SELLERS') return { text: 'SELLERS', color: '#ef4444', bg: 'rgba(239,68,68,0.1)' }
  return { text: 'NEUTRAL', color: '#94a3b8', bg: 'rgba(148,163,184,0.08)' }
}

function nBarsLabel(n, window) {
  if (!n && n !== 0) return '—'
  if (n >= window) return `${n}/${window}` // historial lleno
  return `${n}/${window}` // cargando
}

function nBarsColor(n, window) {
  if (!n) return 'var(--color-text-muted)'
  const pct = n / window
  if (pct >= 0.9) return '#22c55e'  // lleno
  if (pct >= 0.5) return '#f59e0b'  // cargando
  return '#ef4444'                   // pocos datos
}

export default function DeltaEnhancedTable() {
  const of = useStore(useShallow((s) => pickByPrefix(s.indicators?.orderflow || {}, DELTA_TABLE_PREFIXES)))
  const { hoveredTf, rowProps } = useTfLink()
  const buffers = useSparklineStore((s) => s.buffers)
  const PANEL_MIN_WIDTH = '660px'

  const rows = TIMEFRAMES.map((tf) => {
    const win = ACCUM_WINDOW[tf]
    const delta      = of[`delta_${tf}`]
    const deltaCur   = of[`delta_current_${tf}`]
    const accum      = of[`delta_accum_24bars_${tf}`]       // nombre legacy del backend
    const accumN     = of[`delta_accum_24bars_${tf}_n`]     // barras reales cargadas
    const ratio24    = of[`delta_ratio_24bars_${tf}`]        // delta/volTotal de la ventana
    const strength   = of[`delta_strength_${tf}`]
    const dominance  = of[`delta_dominance_${tf}`]
    const buyVol     = of[`delta_buy_volume_${tf}`]
    const sellVol    = of[`delta_sell_volume_${tf}`]
    return { tf, win, delta, deltaCur, accum, accumN, ratio24, strength, dominance, buyVol, sellVol }
  })

  return (
    <div
      className="rounded"
      style={{ backgroundColor: 'var(--color-panel-alt)', border: '1px solid var(--color-border)', height: '100%', width: '100%', display: 'flex', flexDirection: 'column', overflowX: 'auto', overflowY: 'hidden' }}
    >
      <div style={{ minWidth: PANEL_MIN_WIDTH, minHeight: '100%', display: 'flex', flexDirection: 'column' }}>
        {/* Header */}
        <div
          className="px-4 py-2 flex items-center justify-between"
          style={{ borderBottom: '1px solid var(--color-border)' }}
        >
          <div className="flex items-center gap-2">
            <div className="w-1 h-4 rounded" style={{ backgroundColor: 'var(--color-primary)' }} />
            <span className="text-sm font-semibold tracking-widest" style={{ color: 'var(--color-text-secondary)' }}>
              DELTA ORDER FLOW
            </span>
            <span className="text-[10px]" style={{ color: 'var(--color-text-secondary)' }}>
              <InfoTooltip label="?" content={TOOLTIP_DELTA} align="left" />
            </span>
          </div>
          <span className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
            Ventana variable por TF
          </span>
        </div>

        {/* Columnas header */}
        <div
          className="grid px-3 py-1 font-semibold"
          style={{
            gridTemplateColumns: DELTA_GRID_COLUMNS,
            borderBottom: '1px solid var(--color-border)',
            color: 'var(--color-text-muted)',
            fontSize: '10px',
            letterSpacing: '0.05em',
          }}
        >
          <span>TF</span>
          <span className="text-right pr-1">Delta</span>
          <span className="text-right pr-1">D.Actual</span>
          <span className="text-right pr-1">Acum Ventana</span>
          <span className="text-center">Trend</span>
          <span className="text-right pr-1">Ratio</span>
          <span className="text-right pr-1">Fuerza%</span>
          <span className="text-center">Dominio</span>
        </div>

        {/* Filas */}
        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}>
        {rows.map(({ tf, win, delta, deltaCur, accum, accumN, ratio24, strength, dominance, buyVol, sellVol }, i) => {
          const dom = domBadge(dominance)
          const role = ROLE_COLORS[win.role]
          const dataReady = accumN >= win.bars * 0.5  // al menos 50% del historial

          return (
            <div key={tf}>
              {/* Fila principal */}
              <div
                className="grid px-3 py-1 items-center"
                {...rowProps(tf)}
                style={{
                  gridTemplateColumns: DELTA_GRID_COLUMNS,
                  backgroundColor: i % 2 === 1 ? 'var(--color-row-alt)' : 'transparent',
                  borderBottom: '1px solid var(--color-border-row)',
                  fontSize: '11px',
                  fontFamily: 'monospace',
                  transition: 'background-color 0.12s ease, box-shadow 0.12s ease',
                  ...tfHighlight(tf === hoveredTf, tf),
                }}
              >
              {/* TF + badge de rol */}
              <div className="flex flex-col gap-0.5">
                <span style={{ color: 'var(--color-text-secondary)', fontWeight: 600 }}>{tf}</span>
                <span
                  style={{
                    fontSize: '8px',
                    color: role.text,
                    backgroundColor: role.bg,
                    borderRadius: '2px',
                    padding: '0 3px',
                    lineHeight: '12px',
                    display: 'inline-block',
                    letterSpacing: '0.02em',
                  }}
                >
                  {win.role}
                </span>
              </div>

              {/* Delta barra cerrada */}
              <span className="text-right pr-1" style={{ color: deltaColor(delta) }}>
                {fmtDelta(delta)}
              </span>

              {/* Delta barra en curso */}
              <span className="text-right pr-1" style={{ color: deltaColor(deltaCur), opacity: 0.8 }}>
                {fmtDelta(deltaCur)}
              </span>

              {/* Acumulado ventana — con indicador de carga */}
              <div className="text-right pr-1">
                <span
                  style={{
                    color: dataReady ? deltaColor(accum) : '#f59e0b',
                    fontWeight: dataReady ? 600 : 400,
                  }}
                >
                  {fmtDelta(accum)}
                </span>
              </div>

              {/* Sparkline del delta por-barra (en vivo, dinámico) */}
              <div className="flex items-center justify-center">
                <Sparkline data={buffers[`delta_${tf}`]} />
              </div>

              {/* Ratio delta/volumen de la ventana */}
              <span className="text-right pr-1" style={{ color: deltaRatioColor(ratio24) }}>
                {fmtPct(ratio24)}
              </span>

              {/* Fuerza % */}
              <span className="text-right pr-1" style={{ color: 'var(--color-text-secondary)' }}>
                {fmtStrength(strength)}
              </span>

              {/* Dominancia */}
              <div className="flex justify-center">
                <span
                  style={{
                    color: dom.color,
                    backgroundColor: dom.bg,
                    borderRadius: '3px',
                    padding: '1px 4px',
                    fontSize: '9px',
                    letterSpacing: '0.03em',
                    fontWeight: 600,
                  }}
                >
                  {dom.text}
                </span>
              </div>
            </div>

              {/* Sub-fila: info de ventana + progreso de carga */}
              <div
                className="px-3 pb-1 flex items-center justify-between"
                style={{
                  backgroundColor: i % 2 === 1 ? 'var(--color-row-alt)' : 'transparent',
                  borderBottom: i < rows.length - 1 ? '1px solid var(--color-border)' : 'none',
                }}
              >
              {/* Contexto de la ventana */}
              <div className="flex items-center gap-2" style={{ fontSize: '9px', color: 'var(--color-text-muted)' }}>
                <span>
                  Ventana:&nbsp;
                  <span style={{ color: role.text }}>{win.bars}b ≈ {win.label}</span>
                </span>
                {buyVol !== undefined && sellVol !== undefined && (
                  <>
                    <span style={{ color: 'var(--color-border)' }}>│</span>
                    <span>
                      B:&nbsp;<span style={{ color: '#22c55e' }}>{fmtBTC(buyVol)}</span>
                      &nbsp;S:&nbsp;<span style={{ color: '#ef4444' }}>{fmtBTC(sellVol)}</span>
                    </span>
                  </>
                )}
              </div>

              {/* Barra de progreso de carga del historial */}
              <div className="flex items-center gap-1" style={{ fontSize: '9px' }}>
                <span style={{ color: nBarsColor(accumN, win.bars) }}>
                  {nBarsLabel(accumN, win.bars)}
                </span>
                <div
                  style={{
                    width: '40px',
                    height: '3px',
                    backgroundColor: 'var(--color-border)',
                    borderRadius: '2px',
                    overflow: 'hidden',
                  }}
                >
                  <div
                    style={{
                      width: `${Math.min(100, ((accumN || 0) / win.bars) * 100)}%`,
                      height: '100%',
                      backgroundColor: nBarsColor(accumN, win.bars),
                      borderRadius: '2px',
                      transition: 'width 0.5s ease',
                    }}
                  />
                </div>
              </div>
              </div>
            </div>
          )
        })}
        </div>

        {/* Footer: leyenda */}
        <div
          className="px-3 py-1.5 flex flex-wrap gap-x-4 gap-y-1"
          style={{ borderTop: '1px solid var(--color-border)', fontSize: '9px', color: 'var(--color-text-muted)' }}
        >
          <span>
            <span style={{ color: tfColor('5m') }}>●</span> Scalping 5m=8h
          </span>
          <span>
            <span style={{ color: tfColor('15m') }}>●</span> Intradía 15m=16h
          </span>
          <span>
            <span style={{ color: tfColor('1h') }}>●</span> Intradía-L 1h=1d
          </span>
          <span>
            <span style={{ color: tfColor('4h') }}>●</span> Contexto 4h=7d
          </span>
          <span>
            <span style={{ color: tfColor('1D') }}>●</span> Macro 1D=1m
          </span>
          <span style={{ marginLeft: 'auto' }}>
            Ratio = delta / vol_total ventana
          </span>
        </div>
      </div>
    </div>
  )
}

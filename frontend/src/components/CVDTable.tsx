import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { tfColor } from '../utils/colors'
import { useTfLink, tfHighlight } from '../hooks/useTfLink'
import useSparklineStore from '../stores/sparklineStore'
import Sparkline from './Sparkline'
import InfoTooltip from './InfoTooltip'
import { formatNumber } from '../utils/format'
import { pickByPrefix } from '../utils/selectors'

// Lee cvd_{tf}, cvd_change_{tf}, cvd_direction_{tf}, cvd_divergence_{tf}(+_strength/_bars_ago)
// y delta_{tf}. Prefijos 'cvd_' + 'delta_' cubren el 100% de las claves accedidas.
const CVD_TABLE_PREFIXES = ['cvd_', 'delta_']

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

const TOOLTIP_CVD = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      CVD — Cumulative Volume Delta
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Suma acumulada del delta barra a barra. La curva del CVD muestra hacia dónde se acumula presión compradora o vendedora. Las divergencias con precio anticipan agotamientos.
    </div>
    <div style={{ display: 'grid', gap: 5, color: 'var(--color-text-secondary)', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: 'var(--color-text)', fontWeight: 700 }}>CVD</span> = valor acumulado actual del delta en el TF.</div>
      <div><span style={{ color: 'var(--color-text)', fontWeight: 700 }}>Delta</span> = delta de la última barra cerrada del TF.</div>
      <div><span style={{ color: 'var(--color-text)', fontWeight: 700 }}>Cambio</span> = variación del CVD vs barra anterior.</div>
      <div><span style={{ color: '#22c55e', fontWeight: 700 }}>RISING ↑</span> = CVD en alza (compradores acumulan).</div>
      <div><span style={{ color: '#ef4444', fontWeight: 700 }}>FALLING ↓</span> = CVD en baja (vendedores acumulan).</div>
      <div><span style={{ color: '#94a3b8', fontWeight: 700 }}>FLAT →</span> = sin cambio relevante.</div>
      <div><span style={{ color: '#22c55e', fontWeight: 700 }}>ALCISTA ↑↑</span> = precio hace mínimo más bajo pero CVD no — posible piso.</div>
      <div><span style={{ color: '#ef4444', fontWeight: 700 }}>BAJISTA ↓↓</span> = precio hace máximo más alto pero CVD no — posible techo.</div>
      <div style={{ color: 'var(--color-text-secondary)', marginTop: 4 }}>Doble flecha (↑↑/↓↓) = divergencia STRONG. Una flecha = divergencia débil.</div>
    </div>
  </div>
)

// Horizonte operativo por TF — igual que DeltaEnhancedTable
const ACCUM_WINDOW = {
  '5m':  { label: '8h',  role: 'Scalping' },
  '15m': { label: '16h', role: 'Intradía' },
  '1h':  { label: '1d',  role: 'Intradía-L' },
  '4h':  { label: '7d',  role: 'Contexto/IA' },
  '1D':  { label: '1m',  role: 'Macro/IA' },
}

const CVD_GRID_COLUMNS = 'minmax(52px, 0.9fr) minmax(72px, 1fr) 60px minmax(68px, 0.95fr) minmax(68px, 0.95fr) minmax(92px, 1.05fr) minmax(104px, 1.1fr)'

function fmtBTC(val: number | null | undefined): string {
  if (!val && val !== 0) return '—'
  const abs = Math.abs(val)
  if (abs >= 1000) return `${formatNumber(val / 1000, 1)}K`
  return formatNumber(val, 2)
}

function fmtCVD(val: number | null | undefined): string {
  if (val === null || val === undefined) return '—'
  const sign = val > 0 ? '+' : ''
  return `${sign}${fmtBTC(val)}`
}

function directionBadge(dir: string | null | undefined) {
  if (!dir) return { text: '—', color: 'var(--color-text-muted)', bg: 'transparent', icon: '→' }
  if (dir === 'RISING') return { text: 'RISING', color: '#22c55e', bg: 'rgba(34,197,94,0.1)', icon: '↑' }
  if (dir === 'FALLING') return { text: 'FALLING', color: '#ef4444', bg: 'rgba(239,68,68,0.1)', icon: '↓' }
  return { text: 'FLAT', color: '#94a3b8', bg: 'rgba(148,163,184,0.08)', icon: '→' }
}

function divergenceBadge(div: string | null | undefined, strength: string | null | undefined) {
  if (!div) return { text: '—', color: 'var(--color-text-muted)', bg: 'transparent' }
  const isStrong = strength === 'STRONG'
  if (div === 'BULLISH') {
    return {
      text: isStrong ? 'ALCISTA ↑↑' : 'ALCISTA ↑',
      color: '#22c55e',
      bg: isStrong ? 'rgba(34,197,94,0.15)' : 'rgba(34,197,94,0.08)',
    }
  }
  if (div === 'BEARISH') {
    return {
      text: isStrong ? 'BAJISTA ↓↓' : 'BAJISTA ↓',
      color: '#ef4444',
      bg: isStrong ? 'rgba(239,68,68,0.15)' : 'rgba(239,68,68,0.08)',
    }
  }
  return { text: '—', color: 'var(--color-text-muted)', bg: 'transparent' }
}

export default function CVDTable() {
  const of: Record<string, any> = useStore(
    useShallow((s: any) => pickByPrefix(s.indicators?.orderflow || {}, CVD_TABLE_PREFIXES))
  )
  const { hoveredTf, rowProps } = useTfLink()
  const buffers = useSparklineStore((s) => s.buffers)
  const PANEL_MIN_WIDTH = '580px'

  const rows = TIMEFRAMES.map((tf) => {
    const cvd = of[`cvd_${tf}`]
    const change = of[`cvd_change_${tf}`]
    const direction = of[`cvd_direction_${tf}`]
    const divergence = of[`cvd_divergence_${tf}`]
    const divStrength = of[`cvd_divergence_${tf}_strength`]
    const divBarsAgo = of[`cvd_divergence_${tf}_bars_ago`]
    return { tf, win: ACCUM_WINDOW[tf], cvd, change, direction, divergence, divStrength, divBarsAgo }
  })

  return (
    <div className="rounded flex flex-col w-full h-full bg-panel-alt border border-border overflow-x-auto overflow-y-hidden">
      <div style={{ minWidth: PANEL_MIN_WIDTH, minHeight: '100%', display: 'flex', flexDirection: 'column' }}>
        {/* Header */}
        <div className="px-4 py-2 flex items-center justify-between border-b border-border">
          <div className="flex items-center gap-2">
            <div className="w-1 h-4 rounded" style={{ backgroundColor: '#14b8a6' }} />
            <span className="text-sm font-semibold tracking-widest text-fg-dim">
              CUMULATIVE VOLUME DELTA
            </span>
            <span className="text-[10px] text-fg-dim">
              <InfoTooltip label="?" content={TOOLTIP_CVD} align="left" />
            </span>
          </div>
        </div>

        {/* Column Headers */}
        <div
          className="grid px-3 py-1 font-semibold border-b border-border text-fg-muted text-[10px]"
          style={{
            gridTemplateColumns: CVD_GRID_COLUMNS,
            letterSpacing: '0.05em',
          }}
        >
          <span>TF</span>
          <span className="text-right pr-1">CVD</span>
          <span className="text-center">Trend</span>
          <span className="text-right pr-1">Delta</span>
          <span className="text-right pr-1">Cambio</span>
          <span className="text-center">Dirección</span>
          <span className="text-center">Divergencia</span>
        </div>

        {/* Rows */}
        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}>
          {rows.map(({ tf, cvd, change, direction, divergence, divStrength, divBarsAgo }, i) => {
            const dir = directionBadge(direction)
            const div = divergenceBadge(divergence, divStrength)
            const cvdColor = cvd == null ? 'var(--color-text-muted)' : cvd > 0 ? '#22c55e' : cvd < 0 ? '#ef4444' : 'var(--color-neutral)'
            const changeColor = change == null ? 'var(--color-text-muted)' : change > 0 ? '#22c55e' : change < 0 ? '#ef4444' : 'var(--color-neutral)'
            const delta = of[`delta_${tf}`]
            const deltaColor = delta == null ? 'var(--color-text-muted)' : delta > 0 ? '#22c55e' : delta < 0 ? '#ef4444' : 'var(--color-neutral)'

            return (
              <div key={tf}>
                {/* Fila principal */}
                <div
                  className="grid px-3 py-1 items-center"
                  {...rowProps(tf)}
                  style={{
                    gridTemplateColumns: CVD_GRID_COLUMNS,
                    backgroundColor: i % 2 === 1 ? 'var(--color-row-alt)' : 'transparent',
                    borderBottom: '1px solid var(--color-border-row)',
                    fontSize: '11px',
                    fontFamily: 'monospace',
                    transition: 'background-color 0.12s ease, box-shadow 0.12s ease',
                    ...tfHighlight(tf === hoveredTf, tf),
                  }}
                >
                  {/* TF */}
                  <span style={{ color: tfColor(tf), fontWeight: 600 }}>{tf}</span>

                  {/* CVD value */}
                  <span className="text-right pr-1" style={{ color: i % 2 === 1 && cvdColor === '#ef4444' ? 'var(--color-text)' : cvdColor, fontWeight: 600 }}>
                    {i % 2 === 1 && cvdColor === '#ef4444' && <span aria-hidden="true" style={{ color: '#ef4444' }}>●</span>}{fmtCVD(cvd)}
                  </span>

                  {/* Sparkline de tendencia del CVD (acumulado en vivo) */}
                  <div className="flex items-center justify-center">
                    <Sparkline data={buffers[`cvd_${tf}`]} />
                  </div>

                  {/* Delta barra actual */}
                  <span className="text-right pr-1" style={{ color: i % 2 === 1 && deltaColor === '#ef4444' ? 'var(--color-text)' : deltaColor }}>
                    {i % 2 === 1 && deltaColor === '#ef4444' && <span aria-hidden="true" style={{ color: '#ef4444' }}>●</span>}{delta != null ? fmtCVD(delta) : '—'}
                  </span>

                  {/* Cambio (CVD bar-to-bar) */}
                  <span className="text-right pr-1" style={{ color: i % 2 === 1 && changeColor === '#ef4444' ? 'var(--color-text)' : changeColor }}>
                    {i % 2 === 1 && changeColor === '#ef4444' && <span aria-hidden="true" style={{ color: '#ef4444' }}>●</span>}{fmtCVD(change)}
                  </span>

                  {/* Dirección badge */}
                  <div className="flex justify-center">
                    <span
                      style={{
                        color: i % 2 === 1 && dir.color === '#ef4444' ? 'var(--color-text)' : dir.color,
                        backgroundColor: dir.bg,
                        borderRadius: '3px',
                        padding: '1px 6px',
                        fontSize: '9px',
                        fontWeight: 600,
                        letterSpacing: '0.03em',
                      }}
                    >
                      {i % 2 === 1 && dir.color === '#ef4444' && <span aria-hidden="true" style={{ color: '#ef4444' }}>●</span>}{dir.icon} {dir.text}
                    </span>
                  </div>

                  {/* Divergencia badge */}
                  <div className="flex justify-center">
                    <span
                      style={{
                        color: i % 2 === 1 && div.color === '#ef4444' ? 'var(--color-text)' : div.color,
                        backgroundColor: div.bg,
                        borderRadius: '3px',
                        padding: '1px 6px',
                        fontSize: '9px',
                        fontWeight: 600,
                        letterSpacing: '0.03em',
                      }}
                    >
                      {i % 2 === 1 && div.color === '#ef4444' && <span aria-hidden="true" style={{ color: '#ef4444' }}>●</span>}{div.text}
                    </span>
                  </div>
                </div>

                {/* Sub-fila: divergencia recencia */}
                {divergence && divBarsAgo != null && (
                  <div
                    className="px-3 pb-1 flex items-center"
                    style={{
                      backgroundColor: i % 2 === 1 ? 'var(--color-row-alt)' : 'transparent',
                      borderBottom: i < rows.length - 1 ? '1px solid var(--color-border-row)' : 'none',
                      fontSize: '9px',
                      color: 'var(--color-text-muted)',
                    }}
                  >
                    <span>
                      Divergencia {divStrength === 'STRONG' ? 'fuerte' : 'débil'} — hace{' '}
                      <span style={{ color: divStrength === 'STRONG' ? (i % 2 === 1 && div.color === '#ef4444' ? 'var(--color-text)' : div.color) : 'var(--color-text-muted)' }}>
                        {divStrength === 'STRONG' && i % 2 === 1 && div.color === '#ef4444' && <span aria-hidden="true" style={{ color: '#ef4444' }}>●</span>}{divBarsAgo} barras
                      </span>
                    </span>
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}

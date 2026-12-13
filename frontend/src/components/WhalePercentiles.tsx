import { useState, useRef } from 'react'
import { createPortal } from 'react-dom'
import useStore from '../hooks/useStore'
import { formatNumber } from '../utils/format'
import { tfColor } from '../utils/colors'

const WINDOWS = ['5m', '15m', '1h']
const TF_LABELS = { '5m': '5m', '15m': '15m', '1h': '1h' }

function regimeStyle(regime) {
  switch (regime) {
    case 'EXTREME':   return { color: '#ef4444', bg: 'rgba(239,68,68,0.15)',   label: 'EXTREMO'   }
    case 'HIGH':      return { color: '#f59e0b', bg: 'rgba(245,158,11,0.12)',  label: 'ALTO'      }
    case 'ABOVE_AVG': return { color: '#22d3ee', bg: 'rgba(34,211,238,0.10)', label: 'SOBRE AVG' }
    case 'NORMAL':    return { color: '#94a3b8', bg: 'transparent',            label: 'NORMAL'    }
    case 'LOW':       return { color: '#94a3b8', bg: 'transparent',            label: 'BAJO'      }
    default:          return { color: '#94a3b8', bg: 'transparent',            label: '—'         }
  }
}

function dominantStyle(dominant) {
  if (dominant === 'BUY')  return { color: '#22c55e', label: 'BUY ▲' }
  if (dominant === 'SELL') return { color: '#ef4444', label: 'SELL ▼' }
  return { color: '#94a3b8', label: 'NEUTRO' }
}

function redOnAlternate(color, alternate) {
  return alternate && color === '#ef4444'
    ? { color: 'var(--color-text)', boxShadow: 'inset 2px 0 #ef4444' }
    : { color }
}

function fmtPct(val) {
  if (val == null) return '—'
  return `P${Math.round(val)}`
}

function pctColor(val) {
  if (val == null) return '#94a3b8'
  if (val >= 95) return '#ef4444'
  if (val >= 80) return '#f59e0b'
  if (val >= 60) return '#22d3ee'
  if (val >= 40) return '#94a3b8'
  return '#94a3b8'
}

// ─── Tooltip content ──────────────────────────────────────────────────────────

const TOOLTIP_VNT = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      VNT — Ventana de lectura
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Cómo interpretar rápido la actividad whale por ventana:
    </div>
    <div style={{ display: 'grid', gap: 5, color: 'var(--color-text-secondary)', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: '#f59e0b', fontWeight: 700 }}>TOT alto + BUY ▲</span> = whales activos y presión compradora clara.</div>
      <div><span style={{ color: '#f59e0b', fontWeight: 700 }}>TOT alto + SELL ▼</span> = whales activos y presión vendedora clara.</div>
      <div><span style={{ color: '#94a3b8', fontWeight: 700 }}>TOT alto + NEUTRO</span> = mucha actividad institucional, pero pelea; no asumir dirección.</div>
      <div><span style={{ color: '#22d3ee', fontWeight: 700 }}>B alto + S alto</span> = guerra de flujo; mirá DOM, Delta y CVD antes de operar.</div>
      <div><span style={{ color: '#94a3b8', fontWeight: 700 }}>TOT bajo</span> = poca participación whale; menor peso operativo.</div>
    </div>
  </div>
)

const TOOLTIP_PCT_B = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      🐳 B — Percentil Whale BUY
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Posición del conteo actual de whales compradoras vs su propio historial
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['P ≥ 95', '#ef4444', 'Excepcional. Acumulación agresiva de whales.'],
          ['P ≥ 80', '#f59e0b', 'Alto. Presión compradora institucional.'],
          ['P ≥ 60', '#22d3ee', 'Sobre promedio. Interés comprador elevado.'],
          ['P ≥ 40', '#94a3b8', 'Normal. Sin señal relevante.'],
          ['P < 40',  '#94a3b8', 'Bajo. Poca actividad compradora whale.'],
        ].map(([range, color, desc]) => (
          <tr key={range} style={{ borderBottom: '1px solid var(--color-border)' }}>
            <td style={{ color, fontWeight: 700, paddingRight: 8, paddingTop: 3, paddingBottom: 3, whiteSpace: 'nowrap' }}>{range}</td>
            <td style={{ color: 'var(--color-text-secondary)' }}>{desc}</td>
          </tr>
        ))}
      </tbody>
    </table>
    <div style={{ marginTop: 8, padding: '5px 7px', backgroundColor: 'var(--color-panel-alt)', borderRadius: 4, borderLeft: '2px solid var(--color-border-strong)' }}>
      <div style={{ color: 'var(--color-text-secondary)', fontSize: '0.6rem', fontStyle: 'italic' }}>
        Whale = órdenes ≥ 0.1 BTC. Percentil vs historial de snapshots de esa ventana.
      </div>
    </div>
  </div>
)

const TOOLTIP_PCT_S = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      🐳 S — Percentil Whale SELL
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Posición del conteo actual de whales vendedoras vs su propio historial
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['P ≥ 95', '#ef4444', 'Excepcional. Distribución agresiva de whales.'],
          ['P ≥ 80', '#f59e0b', 'Alto. Presión vendedora institucional.'],
          ['P ≥ 60', '#22d3ee', 'Sobre promedio. Interés vendedor elevado.'],
          ['P ≥ 40', '#94a3b8', 'Normal. Sin señal relevante.'],
          ['P < 40',  '#94a3b8', 'Bajo. Poca actividad vendedora whale.'],
        ].map(([range, color, desc]) => (
          <tr key={range} style={{ borderBottom: '1px solid var(--color-border)' }}>
            <td style={{ color, fontWeight: 700, paddingRight: 8, paddingTop: 3, paddingBottom: 3, whiteSpace: 'nowrap' }}>{range}</td>
            <td style={{ color: 'var(--color-text-secondary)' }}>{desc}</td>
          </tr>
        ))}
      </tbody>
    </table>
    <div style={{ marginTop: 8, padding: '5px 7px', backgroundColor: 'var(--color-panel-alt)', borderRadius: 4, borderLeft: '2px solid var(--color-border-strong)' }}>
      <div style={{ color: 'var(--color-text-secondary)', fontSize: '0.6rem', fontStyle: 'italic' }}>
        Comparar 🐳 B vs 🐳 S revela si la presión institucional es compradora o vendedora.
      </div>
    </div>
  </div>
)

const TOOLTIP_TOT = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      TOT — Percentil Total Whale
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Percentil del total whale (BUY + SELL). Determina el Régimen.
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['P ≥ 95', '#ef4444', 'Excepcional. Evento de alta actividad institucional.'],
          ['P ≥ 80', '#f59e0b', 'Alto. Whales activos en ambas direcciones.'],
          ['P ≥ 60', '#22d3ee', 'Sobre promedio.'],
          ['P ≥ 40', '#94a3b8', 'Normal.'],
          ['P < 40',  '#94a3b8', 'Bajo. Sin presencia institucional.'],
        ].map(([range, color, desc]) => (
          <tr key={range} style={{ borderBottom: '1px solid var(--color-border)' }}>
            <td style={{ color, fontWeight: 700, paddingRight: 8, paddingTop: 3, paddingBottom: 3, whiteSpace: 'nowrap' }}>{range}</td>
            <td style={{ color: 'var(--color-text-secondary)' }}>{desc}</td>
          </tr>
        ))}
      </tbody>
    </table>
    <div style={{ marginTop: 8, padding: '5px 7px', backgroundColor: 'var(--color-panel-alt)', borderRadius: 4, borderLeft: '2px solid var(--color-border-strong)' }}>
      <div style={{ color: 'var(--color-text-secondary)', fontSize: '0.6rem', fontStyle: 'italic' }}>
        TOT alto + Sesgo NEUTRO = whales activos sin dirección. TOT alto + BUY/SELL = señal direccional fuerte.
      </div>
    </div>
  </div>
)

const TOOLTIP_REGIME = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      RÉGIMEN — Clasificación de actividad whale
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Derivado del percentil TOT (total whale BUY + SELL)
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['EXTREMO',   '#ef4444', 'P ≥ 95 — Evento excepcional.'],
          ['ALTO',      '#f59e0b', 'P ≥ 80 — Actividad institucional elevada.'],
          ['SOBRE AVG', '#22d3ee', 'P ≥ 60 — Por encima del promedio histórico.'],
          ['NORMAL',    '#94a3b8', 'P ≥ 40 — Actividad dentro de lo esperado.'],
          ['BAJO',      '#94a3b8', 'P < 40 — Poca presencia institucional.'],
        ].map(([range, color, desc]) => (
          <tr key={range} style={{ borderBottom: '1px solid var(--color-border)' }}>
            <td style={{ color, fontWeight: 700, paddingRight: 8, paddingTop: 3, paddingBottom: 3, whiteSpace: 'nowrap' }}>{range}</td>
            <td style={{ color: 'var(--color-text-secondary)' }}>{desc}</td>
          </tr>
        ))}
      </tbody>
    </table>
  </div>
)

const TOOLTIP_SESGO = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      SESGO — Dirección dominante whale
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Compara volumen whale comprador vs vendedor en la ventana
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['BUY ▲',  '#22c55e', 'Vol BUY > Vol SELL × 1.3 — Presión compradora dominante.'],
          ['SELL ▼', '#ef4444', 'Vol SELL > Vol BUY × 1.3 — Presión vendedora dominante.'],
          ['NEUTRO', '#94a3b8', 'Sin sesgo claro. Whales en ambas direcciones.'],
        ].map(([range, color, desc]) => (
          <tr key={range} style={{ borderBottom: '1px solid var(--color-border)' }}>
            <td style={{ color, fontWeight: 700, paddingRight: 8, paddingTop: 3, paddingBottom: 3, whiteSpace: 'nowrap' }}>{range}</td>
            <td style={{ color: 'var(--color-text-secondary)' }}>{desc}</td>
          </tr>
        ))}
      </tbody>
    </table>
    <div style={{ marginTop: 8, padding: '5px 7px', backgroundColor: 'var(--color-panel-alt)', borderRadius: 4, borderLeft: '2px solid var(--color-border-strong)' }}>
      <div style={{ color: 'var(--color-text-secondary)', fontSize: '0.6rem', fontStyle: 'italic' }}>
        Umbral 1.3× — un lado debe superar al otro por 30% para ser sesgo real.
      </div>
    </div>
  </div>
)

// ─── ColumnTooltip ────────────────────────────────────────────────────────────

function ColumnTooltip({ label, content, align = 'right' }) {
  const [visible, setVisible] = useState(false)
  const [coords, setCoords] = useState({ top: 0, left: 0 })
  const ref = useRef(null)

  const show = () => {
    if (ref.current) {
      const rect = ref.current.getBoundingClientRect()
      setCoords({
        top: rect.bottom + window.scrollY + 6,
        left: align === 'right'
          ? rect.right + window.scrollX - 310
          : rect.left + window.scrollX,
      })
    }
    setVisible(true)
  }

  return (
    <span
      ref={ref}
      style={{ cursor: 'help', display: 'inline-block' }}
      onMouseEnter={show}
      onMouseLeave={() => setVisible(false)}
    >
      <span style={{ borderBottom: '1px dashed var(--color-border-strong)', paddingBottom: 1 }}>{label}</span>
      {visible && createPortal(
        <div style={{
          position: 'absolute',
          top: coords.top,
          left: coords.left,
          zIndex: 99999,
          backgroundColor: 'var(--color-panel)',
          border: '1px solid var(--color-border)',
          borderRadius: 6,
          padding: '10px 12px',
          width: 310,
          boxShadow: '0 8px 32px var(--color-panel-alt)',
          pointerEvents: 'none',
          fontFamily: 'monospace',
          fontSize: '0.7rem',
        }}>
          {content}
        </div>,
        document.body
      )}
    </span>
  )
}

// ─── Main component ───────────────────────────────────────────────────────────

export default function WhalePercentiles() {
  // Select only the specific keys this component reads instead of the whole
  // orderflow module object (which gets a new reference every 150ms flush).
  // This also removes the useless useMemo that never cached because `of` always
  // had a new reference.
  const pct5m  = useStore((s) => s.indicators?.orderflow?.aggressive_percentile_5m  || null)
  const pct15m = useStore((s) => s.indicators?.orderflow?.aggressive_percentile_15m || null)
  const pct1h  = useStore((s) => s.indicators?.orderflow?.aggressive_percentile_1h  || null)

  const pctStats = { '5m': pct5m, '15m': pct15m, '1h': pct1h }

  const hasData = WINDOWS.some((tf) => pctStats[tf]?.total_whale_pct != null)

  return (
    <div
      className="rounded bg-panel-alt border border-border"
      style={{ width: '100%' }}
    >
      {/* Header */}
      <div
        className="px-3 py-2 flex items-center gap-2"
        style={{ borderBottom: '2px solid var(--color-border)' }}
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: 'var(--color-primary)' }} />
        <span className="text-fg-dim" style={{ fontSize: '11px', fontWeight: 700, letterSpacing: '0.08em' }}>
          ACTIVIDAD WHALE — PERCENTILES
        </span>
      </div>

      {!hasData ? (
        <div className="px-3 py-3 text-center" style={{ color: 'var(--color-text-muted)', fontSize: '11px', fontStyle: 'italic' }}>
          Acumulando historial (mín. 5 barras)...
        </div>
      ) : (
        <>
          {/* Column headers */}
          <div
            className="grid px-3 py-1.5 font-mono font-semibold border-b border-border text-fg-muted"
            style={{
              gridTemplateColumns: '36px 1fr 1fr 1fr 80px 60px',
              fontSize: '11px',
            }}
          >
            <span><ColumnTooltip label="VNT" content={TOOLTIP_VNT} align="left" /></span>
            <span className="text-center">
              <ColumnTooltip label="🐳 B" content={TOOLTIP_PCT_B} align="left" />
            </span>
            <span className="text-center">
              <ColumnTooltip label="🐳 S" content={TOOLTIP_PCT_S} align="left" />
            </span>
            <span className="text-center">
              <ColumnTooltip label="TOT" content={TOOLTIP_TOT} align="left" />
            </span>
            <span className="text-center">
              <ColumnTooltip label="Régimen" content={TOOLTIP_REGIME} align="left" />
            </span>
            <span className="text-center">
              <ColumnTooltip label="Sesgo" content={TOOLTIP_SESGO} align="left" />
            </span>
          </div>

          {/* Data rows */}
          {WINDOWS.map((tf, i) => {
            const stats = pctStats[tf]
            if (!stats) return null

            const totalPct = stats.total_whale_pct
            const regime   = regimeStyle(stats.regime)
            const dominant = dominantStyle(stats.dominant)

            return (
              <div key={tf}>
                {/* Main row */}
                <div
                  className="grid px-3 py-2 font-mono items-center"
                  style={{
                    gridTemplateColumns: '36px 1fr 1fr 1fr 80px 60px',
                    backgroundColor: i % 2 === 1 ? 'var(--color-row-alt)' : 'transparent',
                    borderBottom: '1px solid var(--color-border-row)',
                    fontSize: '13px',
                  }}
                >
                  <span style={{ color: tfColor(tf), fontWeight: 600, fontSize: '12px' }}>{TF_LABELS[tf]}</span>

                  <span className="text-center" style={{ ...redOnAlternate(pctColor(stats.whale_buy_pct), i % 2 === 1), fontWeight: 700 }}>
                    {fmtPct(stats.whale_buy_pct)}
                  </span>

                  <span className="text-center" style={{ ...redOnAlternate(pctColor(stats.whale_sell_pct), i % 2 === 1), fontWeight: 700 }}>
                    {fmtPct(stats.whale_sell_pct)}
                  </span>

                  <span className="text-center" style={{ ...redOnAlternate(pctColor(totalPct), i % 2 === 1), fontWeight: 700 }}>
                    {fmtPct(totalPct)}
                  </span>

                  <div className="flex justify-center">
                    {stats.regime ? (
                      <span style={{
                        ...redOnAlternate(regime.color, i % 2 === 1),
                        backgroundColor: regime.bg,
                        borderRadius: '3px',
                        padding: '1px 5px',
                        fontSize: '10px',
                        fontWeight: 700,
                      }}>
                        {regime.label}
                      </span>
                    ) : (
                      <span style={{ color: 'var(--color-text-muted)' }}>—</span>
                    )}
                  </div>

                  <span className="text-center" style={{ ...redOnAlternate(dominant.color, i % 2 === 1), fontWeight: 700, fontSize: '11px' }}>
                    {dominant.label}
                  </span>
                </div>

                {/* Detail sub-row */}
                {(() => {
                  const wB = stats.whale_buy_now  ?? 0
                  const wS = stats.whale_sell_now ?? 0
                  const vB = stats.whale_vol_buy  ?? 0
                  const vS = stats.whale_vol_sell ?? 0
                  if (wB === 0 && wS === 0) return null
                  return (
                    <div
                      className="px-3 pb-1.5 font-mono"
                      style={{ fontSize: '10px', color: 'var(--color-text-muted)', borderBottom: '1px solid var(--color-border-row)' }}
                    >
                      <span style={{ color: 'var(--color-text-muted)' }}>{tf} →</span>{' '}
                      <span style={{ color: '#22c55e' }}>🐳{wB} ({formatNumber(vB, 1)} BTC)</span>
                      {' '}
                      <span style={{ color: '#ef4444' }}>🐳{wS} ({formatNumber(vS, 1)} BTC)</span>
                    </div>
                  )
                })()}
              </div>
            )
          })}
        </>
      )}
    </div>
  )
}

import { useState, useRef } from 'react'
import { createPortal } from 'react-dom'
import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { tfColor } from '../utils/colors'
import { formatNumber } from '../utils/format'
import { pickByPrefix } from '../utils/selectors'

const TFS = ['5m', '15m', '1h', '4h', '1D', '1W']

// Lee exclusivamente volume_{tf}(+_avg/_zscore/_percentile/_unusual/_increasing/
// _regime/_lookback). Prefijo 'volume_' cubre 100%.
const VOLUME_ANALYSIS_TABLE_PREFIXES = ['volume_']

// Color coding for regime
function regimeColor(regime) {
  switch (regime) {
    case 'EXPLOSIVE': return '#ef4444'
    case 'HIGH': return '#f59e0b'
    case 'NORMAL': return '#94a3b8'
    case 'LOW': return '#3b82f6'
    case 'DEAD': return '#94a3b8'
    default: return '#94a3b8'
  }
}

function regimeBg(regime) {
  switch (regime) {
    case 'EXPLOSIVE': return 'rgba(239,68,68,0.15)'
    case 'HIGH': return 'rgba(245,158,11,0.1)'
    default: return 'transparent'
  }
}

function trendIcon(increasing) {
  switch (increasing) {
    case 'SURGE': return '⬆⬆'
    case 'RISING': return '⬆'
    case 'NORMAL': return '—'
    case 'DECLINING': return '⬇'
    case 'DRY': return '⬇⬇'
    default: return '—'
  }
}

function trendColor(increasing) {
  switch (increasing) {
    case 'SURGE': return '#22c55e'
    case 'RISING': return '#4ade80'
    case 'NORMAL': return '#94a3b8'
    case 'DECLINING': return '#f59e0b'
    case 'DRY': return '#ef4444'
    default: return '#94a3b8'
  }
}

function fmtVol(val) {
  if (val == null) return '—'
  if (val >= 1000) return `${formatNumber(val / 1000, 1)}K`
  return formatNumber(val, 2)
}

function fmtPct(val) {
  if (val == null) return '—'
  return `P${Math.round(val)}`
}

function fmtZscore(val) {
  if (val == null) return '—'
  const sign = val >= 0 ? '+' : ''
  return `${sign}${formatNumber(val, 1)}σ`
}

function zscoreColor(val) {
  if (val == null) return 'var(--color-text-muted)'
  if (val >= 2) return '#ef4444'
  if (val >= 1) return '#f59e0b'
  if (val <= -1) return '#3b82f6'
  return '#94a3b8'
}

// ─── Tooltip content ─────────────────────────────────────────────────────────

const TOOLTIP_Z = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      Z-SCORE — Desviaciones estándar del promedio
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Z = (Vol actual − Avg) / StdDev
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['≤ −2.0', '#ef4444', 'Volumen anormalmente bajo. Sin participación.'],
          ['−2 a −1', '#3b82f6', 'Volumen bajo. Señales menos confiables.'],
          ['−1 a  0', '#94a3b8', 'Levemente bajo. Operable, sin convicción.'],
          [' 0 a +1', '#94a3b8', 'Normal. Condiciones estándar.'],
          ['+1 a +2', '#f59e0b', 'Volumen alto. Señales con más peso.'],
          ['> +2.0', '#ef4444', 'Evento significativo. Revisar contexto.'],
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
        Z solo mide magnitud, no dirección. Combiná con Delta y CVD para saber si el volumen es comprador o vendedor.
      </div>
    </div>
  </div>
)

const TOOLTIP_P = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      PERCENTIL — Posición vs historia
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      P60 = el 60% de velas históricas tuvieron menos volumen que esta
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['P < 25',  '#3b82f6', 'Muy bajo. Mercado dormido. Evitar scalping.'],
          ['P25–75', '#cbd5e1', 'Normal. Aplicar estrategia estándar.'],
          ['P > 75',  '#f59e0b', 'Elevado. Participación real. Buenas condiciones.'],
          ['P > 90',  '#ef4444', 'Excepcional. Evento, liquidación o noticia macro.'],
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
        El percentil es más honesto que el Z-score para volumen porque la distribución tiene cola derecha larga.
      </div>
    </div>
  </div>
)

const TOOLTIP_TREND = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      TREND — Dirección del volumen reciente
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Ratio = SMA corta / SMA larga del volumen en ese TF
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['⬆⬆ SURGE',    '#22c55e', 'Ratio > 1.3 — Volumen acelerando fuerte.'],
          ['⬆  RISING',   '#4ade80', 'Ratio > 1.1 — Volumen en aumento.'],
          ['—  NORMAL',   '#cbd5e1', 'Ratio 0.9–1.1 — Volumen estable.'],
          ['⬇  DECLINING','#f59e0b', 'Ratio < 0.9 — Volumen bajando.'],
          ['⬇⬇ DRY',      '#ef4444', 'Ratio < 0.7 — Volumen secándose.'],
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
        Trend mide momentum del volumen, no del precio. SURGE de volumen sin movimiento de precio = absorción.
      </div>
    </div>
  </div>
)

const TOOLTIP_REGIME = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      REGIME — Clasificación absoluta del volumen
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Derivado directo del percentil histórico (P)
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['EXPLOSIVE', '#ef4444', 'P ≥ 95 — Evento excepcional. Máxima alerta.'],
          ['HIGH',      '#f59e0b', 'P ≥ 75 — Participación elevada. Buenas condiciones.'],
          ['NORMAL',    '#cbd5e1', 'P 25–74 — Volumen dentro de lo esperado.'],
          ['LOW',       '#3b82f6', 'P 10–24 — Participación baja. Señales débiles.'],
          ['DEAD',      '#94a3b8', 'P < 10 — Sin participación. No operar scalping.'],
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
        Regime = lectura de estado. Trend = dirección. Podés tener DEAD con RISING si el volumen sube pero sigue siendo históricamente bajo.
      </div>
    </div>
  </div>
)

// ─── ColumnTooltip component ──────────────────────────────────────────────────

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
      style={{ position: 'relative', cursor: 'help', display: 'inline-block' }}
      onMouseEnter={show}
      onMouseLeave={() => setVisible(false)}
    >
      <span style={{ borderBottom: '1px dashed var(--color-border-strong)', paddingBottom: 1 }}>{label}</span>
      {visible && createPortal(
        <div
          style={{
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
          }}
        >
          {content}
        </div>,
        document.body
      )}
    </span>
  )
}

// ─── Main component ───────────────────────────────────────────────────────────

export default function VolumeAnalysisTable() {
  const general = useStore(useShallow((s) => pickByPrefix(s.indicators?.general || {}, VOLUME_ANALYSIS_TABLE_PREFIXES)))

  const rows = TFS.map((tf) => ({
    tf,
    volume: general[`volume_${tf}`],
    avg: general[`volume_${tf}_avg`],
    zscore: general[`volume_${tf}_zscore`],
    percentile: general[`volume_${tf}_percentile`],
    unusual: general[`volume_${tf}_unusual`],
    increasing: general[`volume_${tf}_increasing`],
    regime: general[`volume_${tf}_regime`],
    lookback: general[`volume_${tf}_lookback`],
  }))

  return (
    <div className="rounded bg-panel-alt border border-border" style={{ height: '100%', width: '100%', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      {/* Header */}
      <div className="px-4 py-2 flex items-center justify-between border-b border-border">
        <div className="flex items-center gap-2">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: 'var(--color-primary)' }} />
          <span className="text-sm font-semibold tracking-widest text-fg-dim">
            VOLUME ANALYSIS
          </span>
        </div>
      </div>

      {/* Column Headers */}
      <div className="font-mono text-xs" style={{ flex: 1 }}>
        <div
          className="grid px-3 py-1 font-semibold border-b border-border text-fg-muted"
          style={{
            gridTemplateColumns: '2.5fr 3fr 3fr 2fr 1.5fr 2fr 3fr',
          }}
        >
          <span>TF</span>
          <span className="text-right">Vol</span>
          <span className="text-right">Avg</span>
          <span className="text-right">
            <ColumnTooltip label="Z" content={TOOLTIP_Z} align="right" />
          </span>
          <span className="text-right">
            <ColumnTooltip label="P" content={TOOLTIP_P} align="right" />
          </span>
          <span className="text-center">
            <ColumnTooltip label="Trend" content={TOOLTIP_TREND} align="left" />
          </span>
          <span className="text-center">
            <ColumnTooltip label="Regime" content={TOOLTIP_REGIME} align="left" />
          </span>
        </div>

        {/* Rows */}
        {rows.map(({ tf, volume, avg, zscore, percentile, unusual, increasing, regime, lookback }) => (
          <div
            key={tf}
            className="grid px-3 py-1 items-center"
            style={{
              gridTemplateColumns: '2.5fr 3fr 3fr 2fr 1.5fr 2fr 3fr',
              borderBottom: '1px solid var(--color-border-row)',
              backgroundColor: unusual ? 'rgba(239,68,68,0.08)' : 'transparent',
            }}
          >
            <span style={{ color: tfColor(tf), fontWeight: 600 }}>
              {tf}
              {lookback && (
                <span style={{ color: 'var(--color-text-muted)', fontSize: '0.6rem', marginLeft: '2px' }}>
                  {lookback}
                </span>
              )}
            </span>
            <span className="text-right" style={{ color: unusual ? '#ef4444' : 'var(--color-text)' }}>
              {fmtVol(volume)}{unusual ? ' !' : ''}
            </span>
            <span className="text-right" style={{ color: 'var(--color-text-muted)' }}>{fmtVol(avg)}</span>
            <span className="text-right" style={{ color: zscoreColor(zscore) }}>
              {fmtZscore(zscore)}
            </span>
            <span className="text-right" style={{ color: '#94a3b8' }}>{fmtPct(percentile)}</span>
            <span className="text-center" style={{ color: trendColor(increasing) }}>
              {trendIcon(increasing)}
            </span>
            <span
              className="text-center rounded px-1"
              style={{
                color: regimeColor(regime),
                backgroundColor: regimeBg(regime),
                fontSize: '0.65rem',
                fontWeight: 600,
              }}
            >
              {regime || '—'}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}

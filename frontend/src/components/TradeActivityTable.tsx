import { useState, useRef } from 'react'
import { createPortal } from 'react-dom'
import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { tfColor } from '../utils/colors'
import { formatNumber } from '../utils/format'
import { pickByPrefix } from '../utils/selectors'

const TFS = ['5m', '15m', '1h', '4h', '1D', '1W']

// Lee exclusivamente trades_{tf}(+_avg/_zscore/_percentile/_unusual/_increasing/
// _regime/_vol_divergence/_lookback). Prefijo 'trades_' cubre 100%.
const TRADE_ACTIVITY_TABLE_PREFIXES = ['trades_']

function regimeColor(regime) {
  switch (regime) {
    case 'FRENZY': return '#ef4444'
    case 'ACTIVE': return '#f59e0b'
    case 'NORMAL': return '#94a3b8'
    case 'QUIET': return '#3b82f6'
    case 'DEAD': return '#94a3b8'
    default: return '#94a3b8'
  }
}

function regimeBg(regime) {
  switch (regime) {
    case 'FRENZY': return 'rgba(239,68,68,0.15)'
    case 'ACTIVE': return 'rgba(245,158,11,0.1)'
    default: return 'transparent'
  }
}

function divColor(div) {
  switch (div) {
    case 'WHALE': return '#f59e0b'   // yellow - institutional
    case 'RETAIL': return '#ef4444'  // red - noise
    case 'NEUTRAL': return '#94a3b8'
    default: return '#94a3b8'
  }
}

function divBg(div) {
  switch (div) {
    case 'WHALE': return 'rgba(245,158,11,0.15)'
    case 'RETAIL': return 'rgba(239,68,68,0.1)'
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

function fmtNum(val) {
  if (val == null) return '—'
  if (val >= 1000000) return `${formatNumber(val / 1000000, 1)}M`
  if (val >= 1000) return `${formatNumber(val / 1000, 1)}K`
  return formatNumber(val, 0)
}

// ─── Tooltip content ──────────────────────────────────────────────────────────

const TOOLTIP_P = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      PERCENTIL — Posición vs historia de trades
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      P60 = el 60% de velas históricas tuvieron menos trades que esta
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['P < 25',  '#3b82f6', 'Muy bajo. Poca actividad. Señales débiles.'],
          ['P25–75',  '#cbd5e1', 'Normal. Condiciones estándar.'],
          ['P > 75',  '#f59e0b', 'Elevado. Mucha actividad. Mayor liquidez.'],
          ['P > 90',  '#ef4444', 'Excepcional. Evento o noticia macro.'],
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
        Trades mide cantidad de operaciones, no tamaño. Combiná con Signal para detectar si son whale o retail.
      </div>
    </div>
  </div>
)

const TOOLTIP_TREND = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      TREND — Dirección de la actividad reciente
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Ratio = SMA6 / SMA24 del conteo de trades en ese TF
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['⬆⬆ SURGE',     '#22c55e', 'Ratio > 2.0 — Actividad explosiva.'],
          ['⬆  RISING',    '#4ade80', 'Ratio > 1.2 — Actividad en aumento.'],
          ['—  NORMAL',    '#cbd5e1', 'Ratio 0.8–1.2 — Actividad estable.'],
          ['⬇  DECLINING', '#f59e0b', 'Ratio < 0.8 — Actividad bajando.'],
          ['⬇⬇ DRY',       '#ef4444', 'Ratio < 0.5 — Escasez de operaciones.'],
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
        Los ratios de Trend en trades usan ventanas más cortas que Volume para mayor sensibilidad al flujo de órdenes.
      </div>
    </div>
  </div>
)

const TOOLTIP_REGIME = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      REGIME — Clasificación absoluta de actividad
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Derivado del percentil de trades (P)
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['FRENZY', '#ef4444', 'P ≥ 95 — Actividad extrema. Máxima alerta.'],
          ['ACTIVE', '#f59e0b', 'P ≥ 75 — Alta actividad. Buenas condiciones.'],
          ['NORMAL', '#cbd5e1', 'P 25–74 — Actividad dentro de lo esperado.'],
          ['QUIET',  '#3b82f6', 'P 10–24 — Actividad baja. Señales menos fiables.'],
          ['DEAD',   '#94a3b8', 'P < 10 — Sin actividad. No operar scalping.'],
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
        Diferencia clave con Volume: aquí FRENZY puede ser retail ruidoso. Confirmá con Signal.
      </div>
    </div>
  </div>
)

const TOOLTIP_SIGNAL = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      SIGNAL — Divergencia volumen vs trades
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Compara el percentil de volumen con el percentil de trades
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['WHALE',   '#f59e0b', 'Vol P≥75 pero Trades P<50 — Pocos trades, tamaño grande. Institucional.'],
          ['RETAIL',  '#ef4444', 'Trades P≥75 pero Vol P<50 — Muchos trades pequeños. Ruido retail.'],
          ['NEUTRAL', '#94a3b8', 'Sin divergencia significativa.'],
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
        WHALE = manos fuertes moviendo tamaño. RETAIL = muchas órdenes chicas, probable noise sin dirección clara.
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

export default function TradeActivityTable() {
  const general = useStore(useShallow((s) => pickByPrefix(s.indicators?.general || {}, TRADE_ACTIVITY_TABLE_PREFIXES)))

  const rows = TFS.map((tf) => ({
    tf,
    trades: general[`trades_${tf}`],
    avg: general[`trades_${tf}_avg`],
    zscore: general[`trades_${tf}_zscore`],
    percentile: general[`trades_${tf}_percentile`],
    unusual: general[`trades_${tf}_unusual`],
    increasing: general[`trades_${tf}_increasing`],
    regime: general[`trades_${tf}_regime`],
    divergence: general[`trades_${tf}_vol_divergence`],
    lookback: general[`trades_${tf}_lookback`],
  }))

  return (
    <div className="rounded bg-panel-alt border border-border" style={{ height: '100%', width: '100%', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      {/* Header */}
      <div className="px-4 py-2 flex items-center gap-2 border-b border-border">
        <div className="w-1 h-4 rounded" style={{ backgroundColor: 'var(--color-primary)' }} />
        <span className="text-sm font-semibold tracking-widest text-fg-dim">
          TRADE ACTIVITY
        </span>
      </div>

      {/* Column Headers */}
      <div className="font-mono text-xs" style={{ flex: 1 }}>
        <div
          className="grid px-3 py-1 font-semibold border-b border-border text-fg-muted"
          style={{
            gridTemplateColumns: '2.5fr 2.5fr 2.5fr 1.5fr 2fr 3fr 3fr',
          }}
        >
          <span>TF</span>
          <span className="text-right">Trades</span>
          <span className="text-right">Avg</span>
          <span className="text-right">
            <ColumnTooltip label="P" content={TOOLTIP_P} align="right" />
          </span>
          <span className="text-center">
            <ColumnTooltip label="Trend" content={TOOLTIP_TREND} align="left" />
          </span>
          <span className="text-center">
            <ColumnTooltip label="Regime" content={TOOLTIP_REGIME} align="left" />
          </span>
          <span className="text-center">
            <ColumnTooltip label="Signal" content={TOOLTIP_SIGNAL} align="left" />
          </span>
        </div>

        {/* Rows */}
        {rows.map(({ tf, trades, avg, percentile, unusual, increasing, regime, divergence, lookback }) => (
          <div
            key={tf}
            className="grid px-3 py-1 items-center"
            style={{
              gridTemplateColumns: '2.5fr 2.5fr 2.5fr 1.5fr 2fr 3fr 3fr',
              borderBottom: '1px solid var(--color-border-row)',
              backgroundColor: divergence === 'WHALE'
                ? 'rgba(245,158,11,0.06)'
                : unusual
                  ? 'rgba(239,68,68,0.06)'
                  : 'transparent',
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
              {fmtNum(trades)}{unusual ? ' !' : ''}
            </span>
            <span className="text-right" style={{ color: 'var(--color-text-muted)' }}>{fmtNum(avg)}</span>
            <span className="text-right" style={{ color: '#94a3b8' }}>
              {percentile != null ? `P${Math.round(percentile)}` : '—'}
            </span>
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
            <span
              className="text-center rounded px-1"
              style={{
                color: divColor(divergence),
                backgroundColor: divBg(divergence),
                fontSize: '0.65rem',
                fontWeight: 600,
              }}
            >
              {divergence || '—'}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}

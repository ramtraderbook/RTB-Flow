import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import InfoTooltip from './InfoTooltip'
import { formatNumber } from '../utils/format'
import { tfColor } from '../utils/colors'
import { pickByPrefix } from '../utils/selectors'

// Lee sweep_detected/direction/volume/price_range/levels/intensity/recent_list y
// sweep_{count|buy|sell|dominant|percentile}_{tf}. Prefijo 'sweep_' cubre 100%.
const SWEEP_TABLE_PREFIXES = ['sweep_']

const TOOLTIP_SWEEPS = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      SWEEPS — Barridas agresivas de liquidez
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Detecta ejecuciones agresivas que barren varios niveles del libro rápidamente.
    </div>
    <div style={{ display: 'grid', gap: 5, color: 'var(--color-text)', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: '#22c55e', fontWeight: 700 }}>BUY ↑</span> = barrida compradora; toma liquidez del ask.</div>
      <div><span style={{ color: '#ef4444', fontWeight: 700 }}>SELL ↓</span> = barrida vendedora; toma liquidez del bid.</div>
      <div><span style={{ color: '#f59e0b', fontWeight: 700 }}>FUERTE/EXTREMO</span> = impulso agresivo fuera de lo normal.</div>
      <div><span style={{ color: '#22d3ee', fontWeight: 700 }}>Dominant</span> = lado dominante por ventana.</div>
      <div><span style={{ color: '#94a3b8', fontWeight: 700 }}>Pct</span> = rareza del evento vs historial.</div>
      <div><span style={{ color: '#f59e0b', fontWeight: 700 }}>Clave</span>: confirmar si hay continuación o solo barrida de stops.</div>
    </div>
  </div>
)

function fmtBTC(val) {
  if (val == null) return '—'
  if (Math.abs(val) >= 1000) return `${formatNumber(val / 1000, 1)}K`
  return formatNumber(val, 3)
}

function fmtTime(ts) {
  if (!ts) return '—'
  return new Date(ts).toLocaleTimeString('es-AR', { hour12: false })
}

function fmtUSD(val) {
  if (val == null) return '—'
  if (val >= 1000) return `$${formatNumber(val / 1000, 1)}K`
  if (val >= 10) return `$${formatNumber(val, 0)}`
  if (val >= 1) return `$${formatNumber(val, 1)}`
  return `$${formatNumber(val, 2)}`   // valores < $1 con 2 decimales
}

function fmtPct(val) {
  if (val == null) return '—'
  return `P${Math.round(val)}`
}

function dirStyle(dir) {
  if (!dir) return { text: '—', color: 'var(--color-text-muted)' }
  return dir === 'BUY' || dir === 'UP'
    ? { text: 'BUY ↑', color: '#22c55e' }
    : { text: 'SELL ↓', color: '#ef4444' }
}

function domStyle(dom) {
  if (!dom || dom === 'BALANCED') return { text: 'BAL', color: '#94a3b8' }
  return dom === 'BUY'
    ? { text: 'BUY', color: '#22c55e' }
    : { text: 'SELL', color: '#ef4444' }
}

function intensityStyle(intensity) {
  switch (intensity) {
    case 'EXTREME': return { text: 'EXTREMO', color: '#ef4444', bg: 'rgba(239,68,68,0.15)' }
    case 'STRONG':  return { text: 'FUERTE',  color: '#f59e0b', bg: 'rgba(245,158,11,0.12)' }
    case 'NORMAL':  return { text: 'NORMAL',  color: '#94a3b8', bg: 'transparent' }
    case 'WEAK':    return { text: 'DÉBIL',   color: 'var(--color-text-muted)', bg: 'transparent' }
    default:        return { text: '—',       color: 'var(--color-text-muted)', bg: 'transparent' }
  }
}

function pctColor(val) {
  if (val == null) return 'var(--color-text-muted)'
  if (val >= 90) return '#ef4444'
  if (val >= 75) return '#f59e0b'
  if (val >= 50) return '#22d3ee'
  return 'var(--color-text-muted)'
}

const WINDOWS = [
  { key: '5m',  countKey: 'sweep_count_5m',  buyKey: 'sweep_buy_5m',  sellKey: 'sweep_sell_5m',  domKey: 'sweep_dominant_5m',  pctKey: 'sweep_percentile_5m'  },
  { key: '15m', countKey: 'sweep_count_15m', buyKey: 'sweep_buy_15m', sellKey: 'sweep_sell_15m', domKey: 'sweep_dominant_15m', pctKey: 'sweep_percentile_15m' },
  { key: '1h',  countKey: 'sweep_count_1h',  buyKey: 'sweep_buy_1h',  sellKey: 'sweep_sell_1h',  domKey: 'sweep_dominant_1h',  pctKey: 'sweep_percentile_1h'  },
]

export default function SweepTable() {
  const of = useStore(useShallow((s) => pickByPrefix(s.indicators?.orderflow || {}, SWEEP_TABLE_PREFIXES)))

  const sweepDetected  = of['sweep_detected']
  const sweepDir       = of['sweep_direction']
  const sweepVol       = of['sweep_volume']
  const sweepRange     = of['sweep_price_range']
  const sweepLevels    = of['sweep_levels']
  const sweepIntensity = of['sweep_intensity']
  const sweepList      = of['sweep_recent_list'] || []

  const dir = dirStyle(sweepDir)
  const intStyle = intensityStyle(sweepIntensity)
  const anyActive = sweepDetected

  return (
    <div
      className="rounded bg-panel-alt"
      style={{
        border: anyActive ? '1px solid #f59e0b' : '1px solid var(--color-border)',
      }}
    >
      {/* Header */}
      <div className="px-4 py-2 flex items-center justify-between flex-shrink-0 border-b border-border">
        <div className="flex items-center gap-2">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: 'var(--color-primary)' }} />
          <span className="text-sm font-semibold tracking-widest text-fg-dim">
            SWEEPS
          </span>
          <span className="text-[10px] text-fg-dim">
            <InfoTooltip label="?" content={TOOLTIP_SWEEPS} align="left" />
          </span>
        </div>
        {sweepDetected && (
          <span
            className="text-xs font-bold px-2 py-0.5 rounded animate-pulse"
            style={{ color: '#f59e0b', backgroundColor: 'rgba(245,158,11,0.15)' }}
          >
            ACTIVO
          </span>
        )}
      </div>

      {/* Panel del último sweep activo */}
      {sweepDetected && (
        <div
          className="px-3 py-2 font-mono border-b border-border"
          style={{ backgroundColor: 'rgba(245,158,11,0.04)' }}
        >
          <div className="flex items-center gap-3 flex-wrap" style={{ fontSize: '11px' }}>
            {/* Dirección */}
            <span style={{ color: dir.color, fontWeight: 700, fontSize: '12px' }}>
              {dir.text}
            </span>

            {/* Intensidad badge */}
            <span
              style={{
                color: intStyle.color,
                backgroundColor: intStyle.bg,
                borderRadius: '3px',
                padding: '1px 6px',
                fontSize: '9px',
                fontWeight: 700,
              }}
            >
              {intStyle.text}
            </span>

            {/* Métricas */}
            <span style={{ color: '#f59e0b' }}>
              {fmtBTC(sweepVol)} BTC
            </span>
            <span style={{ color: '#94a3b8' }}>
              {fmtUSD(sweepRange)} rango
            </span>
            <span style={{ color: 'var(--color-text-secondary)' }}>
              {sweepLevels} niveles
            </span>
          </div>
        </div>
      )}

      {/* Panel multi-ventana con percentiles */}
      <div className="border-b border-border">
        {/* Header columnas */}
        <div
          className="grid px-3 py-0.5 font-mono font-semibold"
          style={{
            gridTemplateColumns: '32px 40px 40px 40px 44px 50px 50px',
            color: 'var(--color-text-muted)',
            fontSize: '9px',
            letterSpacing: '0.05em',
            borderBottom: '1px solid var(--color-border-row)',
          }}
        >
          <span>VNT</span>
          <span className="text-center">TOT</span>
          <span className="text-center">BUY</span>
          <span className="text-center">SELL</span>
          <span className="text-center">DOM</span>
          <span className="text-center">Cnt %</span>
          <span className="text-center">Scr %</span>
        </div>

        {WINDOWS.map(({ key, countKey, buyKey, sellKey, domKey, pctKey }, i) => {
          const count = of[countKey] ?? 0
          const buy   = of[buyKey]   ?? 0
          const sell  = of[sellKey]  ?? 0
          const dom   = of[domKey]
          const pct   = of[pctKey]   || {}
          const ds    = domStyle(dom)

          return (
            <div
              key={key}
              className="grid px-3 py-0.5 font-mono items-center"
              style={{
                gridTemplateColumns: '32px 40px 40px 40px 44px 50px 50px',
                backgroundColor: i % 2 === 1 ? 'var(--color-row-alt)' : 'transparent',
                borderBottom: '1px solid var(--color-border-row)',
                fontSize: '10px',
              }}
            >
              <span style={{ color: tfColor(key), fontWeight: 600 }}>{key}</span>
              <span className="text-center" style={{ color: count > 0 ? '#22d3ee' : 'var(--color-text-muted)', fontWeight: 600 }}>
                {count}
              </span>
              <span className="text-center" style={{ color: buy > 0 ? '#22c55e' : 'var(--color-text-muted)' }}>{buy}</span>
              <span className="text-center" style={{ color: sell > 0 ? '#ef4444' : 'var(--color-text-muted)' }}>{sell}</span>
              <span className="text-center" style={{ color: ds.color, fontWeight: 600, fontSize: '9px' }}>
                {ds.text}
              </span>
              <span className="text-center" style={{ color: pctColor(pct.count_pct), fontWeight: 600 }}>
                {fmtPct(pct.count_pct)}
              </span>
              <span className="text-center" style={{ color: pctColor(pct.score_pct), fontWeight: 600 }}>
                {fmtPct(pct.score_pct)}
              </span>
            </div>
          )
        })}
      </div>

      {/* Lista de sweeps recientes */}
      {sweepList.length === 0 ? (
        <div className="px-4 py-3 text-xs text-center" style={{ color: 'var(--color-text-muted)' }}>
          Sin sweeps recientes
        </div>
      ) : (
        <div className="font-mono" style={{ fontSize: '10px' }}>
          {/* Header tabla */}
          <div
            className="grid px-3 py-0.5 font-semibold border-b border-border"
            style={{
              gridTemplateColumns: '56px 72px 60px 58px 38px',
              color: 'var(--color-text-muted)',
              fontSize: '9px',
              letterSpacing: '0.05em',
            }}
          >
            <span>Hora</span>
            <span className="text-center">Dir</span>
            <span className="text-right pr-1">Vol BTC</span>
            <span className="text-right pr-1">Rango</span>
            <span className="text-center">Niv</span>
          </div>

          {sweepList.slice().reverse().slice(0, 10).map((sweep, i) => {
            const d = dirStyle(sweep.direction || sweep.dir)
            const vol = sweep.volume ?? sweep.vol ?? sweep.volume_total ?? null
            const range = sweep.price_range ?? sweep.range_usd ?? sweep.range ?? null
            return (
              <div
                key={i}
                className="grid px-3 py-0.5 items-center"
                style={{
                  gridTemplateColumns: '56px 72px 60px 58px 38px',
                  borderBottom: '1px solid var(--color-border-row)',
                  backgroundColor: i % 2 === 1 ? 'var(--color-row-alt)' : 'transparent',
                }}
              >
                <span style={{ color: 'var(--color-text-muted)' }}>{fmtTime(sweep.timestamp || sweep.ts)}</span>
                <span className="text-center font-semibold" style={{ color: d.color }}>
                  {d.text}
                </span>
                <span className="text-right pr-1" style={{ color: '#94a3b8' }}>
                  {fmtBTC(vol)}
                </span>
                <span className="text-right pr-1" style={{ color: 'var(--color-text-secondary)' }}>
                  {fmtUSD(range)}
                </span>
                <span className="text-center" style={{ color: 'var(--color-text-secondary)' }}>
                  {sweep.levels ?? '—'}
                </span>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

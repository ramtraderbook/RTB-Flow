import useStore from '../hooks/useStore'
import { useTfLink, tfHighlight } from '../hooks/useTfLink'
import useSparklineStore from '../stores/sparklineStore'
import Sparkline from './Sparkline'
import { useShallow } from 'zustand/react/shallow'
import { tfColor } from '../utils/colors'
import { formatNumber } from '../utils/format'
import InfoTooltip from './InfoTooltip'
import { pickByPrefix } from '../utils/selectors'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

// Lee exclusivamente absorption_*_{tf} (active, buy/sell, buy/sell streak,
// buy/sell cluster, buy/sell strength, percentile). Prefijo 'absorption_' cubre 100%.
const ABSORPTION_TABLE_PREFIXES = ['absorption_']

const TOOLTIP_ABSORPTION = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      ABSORCIÓN — Agresión que no logra desplazar precio
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Mide cuando entran compras/ventas agresivas pero el precio no avanza: alguien las está absorbiendo.
    </div>
    <div style={{ display: 'grid', gap: 5, color: 'var(--color-text)', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: '#22c55e', fontWeight: 700 }}>Compra</span> = compras absorbidas; posible techo si no avanza.</div>
      <div><span style={{ color: '#ef4444', fontWeight: 700 }}>Venta</span> = ventas absorbidas; posible piso si no rompe.</div>
      <div><span style={{ color: '#f59e0b', fontWeight: 700 }}>Cluster</span> = absorción persistente/agrupada; mayor relevancia.</div>
      <div><span style={{ color: '#22c55e', fontWeight: 700 }}>P1 BULL</span> = absorción compradora relevante para rebote.</div>
      <div><span style={{ color: '#ef4444', fontWeight: 700 }}>P1 BEAR</span> = absorción vendedora relevante para rechazo.</div>
      <div><span style={{ color: '#f59e0b', fontWeight: 700 }}>Pct alto</span> = evento raro vs historial.</div>
    </div>
  </div>
)

function fmtPercentile(val) {
  if (val == null || val === undefined) return '—'
  return `P${Math.round(val)}`
}

function percentileColor(val) {
  if (val == null) return 'var(--color-text-muted)'
  if (val >= 90) return '#ef4444'    // top 10% — señal fuerte
  if (val >= 75) return '#f59e0b'    // top 25% — señal básica (umbral absorción)
  if (val >= 50) return '#94a3b8'    // mitad superior — normal
  return 'var(--color-text-muted)'                   // mitad inferior — sin interés
}

function streakBadge(count, side) {
  if (!count || count < 1) return null
  const isBuy = side === 'buy'
  return {
    text: `×${count}`,
    color: isBuy ? '#22c55e' : '#ef4444',
    bg: isBuy ? 'rgba(34,197,94,0.12)' : 'rgba(239,68,68,0.12)',
  }
}

function clusterBadge(buyCluster, sellCluster, strength) {
  if (buyCluster) {
    return {
      text: 'P1 BULL',
      color: '#22c55e',
      bg: 'rgba(34,197,94,0.15)',
      strength: strength ? `${formatNumber(strength, 1)}σ` : '',
    }
  }
  if (sellCluster) {
    return {
      text: 'P1 BEAR',
      color: '#ef4444',
      bg: 'rgba(239,68,68,0.15)',
      strength: strength ? `${formatNumber(strength, 1)}σ` : '',
    }
  }
  return null
}

export default function AbsorptionTable() {
  const of = useStore(useShallow((s) => pickByPrefix(s.indicators?.orderflow || {}, ABSORPTION_TABLE_PREFIXES)))
  const { hoveredTf, rowProps } = useTfLink()
  const buffers = useSparklineStore((s) => s.buffers)

  const absorptionActive = TIMEFRAMES.some((tf) => of[`absorption_active_${tf}`])

  const rows = TIMEFRAMES.map((tf) => {
    const buy = of[`absorption_buy_${tf}`]
    const sell = of[`absorption_sell_${tf}`]
    const buyStreak = of[`absorption_buy_streak_${tf}`] || 0
    const sellStreak = of[`absorption_sell_streak_${tf}`] || 0
    const buyCluster = of[`absorption_buy_cluster_${tf}`]
    const sellCluster = of[`absorption_sell_cluster_${tf}`]
    const buyStrength = of[`absorption_buy_strength_${tf}`]
    const sellStrength = of[`absorption_sell_strength_${tf}`]
    const percentile = of[`absorption_percentile_${tf}`]

    // Strength del cluster activo
    const clusterStr = buyCluster ? buyStrength : sellCluster ? sellStrength : null

    return { tf, buy, sell, buyStreak, sellStreak, buyCluster, sellCluster, clusterStr, percentile }
  })

  return (
    <div
      className="rounded bg-panel-alt"
      style={{
        border: absorptionActive ? '1px solid #f59e0b' : '1px solid var(--color-border)',
      }}
    >
      {/* Header */}
      <div className="px-4 py-2 flex items-center justify-between border-b border-border">
        <div className="flex items-center gap-2">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: 'var(--color-primary)' }} />
          <span className="text-sm font-semibold tracking-widest text-fg-dim">
            ABSORCIÓN
          </span>
          <span className="text-[10px] text-fg-dim">
            <InfoTooltip label="?" content={TOOLTIP_ABSORPTION} align="left" />
          </span>
        </div>
        {absorptionActive && (
          <span
            className="text-xs font-semibold px-2 py-0.5 rounded"
            style={{ color: '#f59e0b', backgroundColor: 'rgba(245,158,11,0.12)' }}
          >
            SEÑAL ACTIVA
          </span>
        )}
      </div>

      {/* Column Headers — grid alineado con las filas (6 tracks, incluye Trend) */}
      <div
        className="grid px-3 py-1 font-semibold border-b border-border text-fg-muted text-[10px]"
        style={{
          gridTemplateColumns: '38px 52px 1fr 1fr 72px 60px',
          letterSpacing: '0.05em',
        }}
      >
        <span>TF</span>
        <span className="text-center">Trend</span>
        <span className="text-center">Compra</span>
        <span className="text-center">Venta</span>
        <span className="text-center">Cluster</span>
        <span className="text-center">Pct</span>
      </div>

      {/* Rows */}
      <div className="font-mono text-xs">
        {rows.map(({ tf, buy, sell, buyStreak, sellStreak, buyCluster, sellCluster, clusterStr, percentile }, i) => {
          const buyStreakBadge = streakBadge(buyStreak, 'buy')
          const sellStreakBadge = streakBadge(sellStreak, 'sell')
          const cluster = clusterBadge(buyCluster, sellCluster, clusterStr)

          return (
            <div
              key={tf}
              className="grid px-3 py-1 items-center"
              {...rowProps(tf)}
              style={{
                gridTemplateColumns: '38px 52px 1fr 1fr 72px 60px',
                backgroundColor: (buyCluster || sellCluster)
                  ? 'rgba(245,158,11,0.04)'
                  : i % 2 === 1 ? 'var(--color-row-alt)' : 'transparent',
                borderBottom: '1px solid var(--color-border-row)',
                fontSize: '11px',
                transition: 'background-color 0.12s ease, box-shadow 0.12s ease',
                ...tfHighlight(tf === hoveredTf, tf),
              }}
            >
              {/* TF con color por rol */}
              <span style={{ color: tfColor(tf), fontWeight: 600 }}>{tf}</span>

              {/* Sparkline: net absorción (buy - sell) en vivo */}
              <div className="flex items-center justify-center">
                <Sparkline data={buffers[`absorp_net_${tf}`]} width={46} />
              </div>

              {/* Absorción Compra */}
              <div className="flex justify-center">
                {buy ? (
                  <span
                    className="inline-flex items-center gap-1 font-semibold"
                    style={{
                      color: '#22c55e',
                      backgroundColor: 'rgba(34,197,94,0.12)',
                      borderRadius: '3px',
                      padding: '1px 6px',
                      fontSize: '9px',
                    }}
                  >
                    ACTIVO
                    {buyStreakBadge && (
                      <span
                        style={{
                          color: buyStreakBadge.color,
                          backgroundColor: buyStreakBadge.bg,
                          borderRadius: '2px',
                          padding: '0 3px',
                          fontSize: '8px',
                        }}
                      >
                        {buyStreakBadge.text}
                      </span>
                    )}
                  </span>
                ) : (
                  <span style={{ color: 'var(--color-text-muted)' }}>—</span>
                )}
              </div>

              {/* Absorción Venta */}
              <div className="flex justify-center">
                {sell ? (
                  <span
                    className="inline-flex items-center gap-1 font-semibold"
                    style={{
                      color: '#ef4444',
                      backgroundColor: 'rgba(239,68,68,0.12)',
                      borderRadius: '3px',
                      padding: '1px 6px',
                      fontSize: '9px',
                    }}
                  >
                    ACTIVO
                    {sellStreakBadge && (
                      <span
                        style={{
                          color: sellStreakBadge.color,
                          backgroundColor: sellStreakBadge.bg,
                          borderRadius: '2px',
                          padding: '0 3px',
                          fontSize: '8px',
                        }}
                      >
                        {sellStreakBadge.text}
                      </span>
                    )}
                  </span>
                ) : (
                  <span style={{ color: 'var(--color-text-muted)' }}>—</span>
                )}
              </div>

              {/* Cluster P1 */}
              <div className="flex justify-center">
                {cluster ? (
                  <span
                    className="inline-flex items-center gap-1 font-bold"
                    style={{
                      color: cluster.color,
                      backgroundColor: cluster.bg,
                      borderRadius: '3px',
                      padding: '1px 6px',
                      fontSize: '9px',
                    }}
                  >
                    {cluster.text}
                    {cluster.strength && (
                      <span style={{ fontSize: '8px', fontWeight: 400, opacity: 0.8 }}>
                        {cluster.strength}
                      </span>
                    )}
                  </span>
                ) : (
                  <span style={{ color: 'var(--color-text-muted)' }}>—</span>
                )}
              </div>

              {/* Percentil del delta actual */}
              <div className="text-center" style={{ color: percentileColor(percentile), fontWeight: 600 }}>
                {fmtPercentile(percentile)}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

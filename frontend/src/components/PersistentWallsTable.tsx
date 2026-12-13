import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { formatNumber } from '../utils/format'

const QUALITY_CONFIG = {
  HIGH:         { color: '#22c55e', bg: '#052e16', label: 'Alta calidad' },
  MEDIUM:       { color: '#3b82f6', bg: '#1e3a5f', label: 'Análisis medio' },
  LOW:          { color: '#f59e0b', bg: '#451a03', label: 'Análisis preliminar' },
  INSUFFICIENT: { color: 'var(--color-text-secondary)', bg: 'var(--color-surface-2)', label: 'Acumulando datos...' },
}

function fmtPrice(val) {
  if (val == null) return '—'
  return val.toLocaleString('es-AR', { minimumFractionDigits: 0, maximumFractionDigits: 0 })
}

function fmtDist(val) {
  if (val == null) return '—'
  const sign = val >= 0 ? '+' : ''
  return `${sign}${formatNumber(val, 2)}%`
}

function fmtStrength(val) {
  if (val == null) return '—'
  return `${formatNumber(val, 1)}x`
}

function fmtPersist(val) {
  if (val == null) return '—'
  return `${formatNumber(val, 0)}%`
}

export default function PersistentWallsTable() {
  const depth = useStore(useShallow((s) => s.indicators?.depth || {}))

  const quality    = depth['persistent_analysis_quality'] || 'INSUFFICIENT'
  const bidCount   = depth['persistent_bid_walls_count'] ?? 0
  const askCount   = depth['persistent_ask_walls_count'] ?? 0
  const qCfg       = QUALITY_CONFIG[quality] || QUALITY_CONFIG.INSUFFICIENT

  // Los muros individuales vienen por REST /api/depth/persistent-walls
  // Este componente muestra los indicadores del store (nearest) y el badge de calidad.
  // Para la tabla completa se fetcha desde el store cuando esté disponible.

  const nearBidPrice    = depth['nearest_persistent_bid_price'] ?? null
  const nearBidStrength = depth['nearest_persistent_bid_strength'] ?? null
  const nearBidDist     = depth['nearest_persistent_bid_dist'] ?? null
  const nearAskPrice    = depth['nearest_persistent_ask_price'] ?? null
  const nearAskStrength = depth['nearest_persistent_ask_strength'] ?? null
  const nearAskDist     = depth['nearest_persistent_ask_dist'] ?? null

  const hasData = quality !== 'INSUFFICIENT'

  return (
    <div className="rounded bg-panel-alt border border-border">
      {/* Header */}
      <div className="px-4 py-2 flex items-center gap-2 justify-between border-b border-border">
        <div className="flex items-center gap-2">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: '#f59e0b' }} />
          <span className="text-sm font-semibold tracking-widest text-fg-dim">Muros Persistentes (24h)</span>
        </div>
        {/* Badge de calidad */}
        <span
          className="text-xs px-2 py-0.5 rounded font-mono"
          style={{ color: qCfg.color, backgroundColor: qCfg.bg }}
        >
          {qCfg.label}
        </span>
      </div>

      {!hasData ? (
        <div className="px-4 py-4 text-xs text-center" style={{ color: 'var(--color-text-muted)' }}>
          El análisis estará disponible en ~10 min.<br />
          <span style={{ color: 'var(--color-text-muted)', fontSize: '10px' }}>30s × 20 snapshots mínimos necesarios</span>
        </div>
      ) : (
        <div className="font-mono text-xs">
          {/* Encabezado */}
          <div
            className="grid px-3 py-1 font-semibold tracking-widest border-b border-border text-fg-muted"
            style={{
              gridTemplateColumns: '40px 90px 48px 64px 72px 70px',
            }}
          >
            <span>Lado</span>
            <span className="text-right pr-1">Precio</span>
            <span className="text-right pr-1">Fuerza</span>
            <span className="text-right pr-1">Persist.</span>
            <span className="text-right pr-1">Dist.</span>
            <span className="text-center">Estado</span>
          </div>

          {/* Fila ASK más cercana */}
          {nearAskPrice != null && (
            <WallRow
              side="ASK"
              price={nearAskPrice}
              strength={nearAskStrength}
              persistence={null}
              dist={nearAskDist}
              isNew={false}
            />
          )}

          {/* Fila BID más cercana */}
          {nearBidPrice != null && (
            <WallRow
              side="BID"
              price={nearBidPrice}
              strength={nearBidStrength}
              persistence={null}
              dist={nearBidDist}
              isNew={false}
            />
          )}

          {nearAskPrice == null && nearBidPrice == null && (
            <div className="px-3 py-2 text-xs" style={{ color: 'var(--color-text-muted)' }}>
              Sin niveles sostenidos en rango ±3%
            </div>
          )}

          {/* Totales */}
          <div
            className="px-3 py-1 flex justify-between border-t border-border"
            style={{ color: 'var(--color-text-muted)', fontSize: '10px' }}
          >
            <span>ASK persistentes: <span style={{ color: askCount > 0 ? '#f43f5e' : 'var(--color-text-muted)' }}>{askCount}</span></span>
            <span>BID persistentes: <span style={{ color: bidCount > 0 ? '#22c55e' : 'var(--color-text-muted)' }}>{bidCount}</span></span>
            <span style={{ color: 'var(--color-text-muted)' }}>ver /api/depth/persistent-walls</span>
          </div>
        </div>
      )}
    </div>
  )
}

function WallRow({ side, price, strength, persistence, dist, isNew }) {
  const isBid = side === 'BID'
  const sideColor = isBid ? '#22c55e' : '#f43f5e'
  const sideBg    = isBid ? '#052e16' : '#2d0a0a'
  const distColor = dist == null ? 'var(--color-text-muted)' : dist >= 0 ? '#f43f5e' : '#22c55e'
  const statusLabel = isNew ? 'NUEVO' : 'PERSIST.'
  const statusColor = isNew ? '#f59e0b' : '#94a3b8'
  // La lista es un RANKING de los niveles mas pesados y sostenidos, no el
  // resultado de un test de significancia: figurar aca no implica ser inusual.
  // La columna Fuerza es la que dice cuan destacado es un nivel (ratio contra
  // el nivel tipico x fraccion del tiempo sostenida).
  const statusTitle = isNew
    ? '⚠️ Apareció recientemente — puede ser spoofing'
    : 'Entre los niveles más pesados y sostenidos del historial 24h (ranking, no umbral)'

  return (
    <div
      className="grid px-3 py-1"
      style={{
        gridTemplateColumns: '40px 90px 48px 64px 72px 70px',
        borderBottom: '1px solid var(--color-border-row)',
        backgroundColor: sideBg + '33',
      }}
    >
      <span
        className="text-xs font-semibold"
        style={{ color: sideColor }}
      >
        {side}
      </span>
      <span className="text-right pr-1" style={{ color: 'var(--color-text-secondary)' }}>
        ${fmtPrice(price)}
      </span>
      <span className="text-right pr-1 text-fg-dim">
        {fmtStrength(strength)}
      </span>
      <span className="text-right pr-1" style={{ color: 'var(--color-text-muted)' }}>
        {fmtPersist(persistence)}
      </span>
      <span className="text-right pr-1" style={{ color: distColor }}>
        {fmtDist(dist)}
      </span>
      <span
        className="text-center text-xs"
        style={{ color: statusColor, fontSize: '10px' }}
        title={statusTitle}
      >
        {statusLabel}
      </span>
    </div>
  )
}

import useStore from '../hooks/useStore'
import { formatNumber, formatUSD, formatTimeMs } from '../utils/format'

export default function LiquidationsTable() {
  const liquidations = useStore((s) => s.liquidations)

  return (
    <div
      className="rounded flex flex-col"
      style={{ backgroundColor: '#111827', border: '1px solid #1e293b' }}
    >
      <div
        className="px-4 py-2 flex items-center gap-2 flex-shrink-0"
        style={{ borderBottom: '1px solid #1e293b' }}
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#ef4444' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">
          LIQUIDACIONES
        </span>
        <span className="ml-auto font-mono text-sm" style={{ color: '#475569' }}>
          {liquidations.length}
        </span>
      </div>

      {/* Header tabla */}
      <div
        className="grid font-mono text-sm px-2 py-1 flex-shrink-0"
        style={{
          gridTemplateColumns: '72px 1fr 1fr 96px 1fr',
          borderBottom: '1px solid #1e293b',
          color: '#475569',
        }}
      >
        <span>Hora</span>
        <span>Precio</span>
        <span>Cantidad</span>
        <span>Side</span>
        <span>Valor USD</span>
      </div>

      {/* Filas scrollables */}
      <div className="overflow-y-auto" style={{ maxHeight: '240px' }}>
        {liquidations.length === 0 ? (
          <div className="p-4 text-center text-sm" style={{ color: '#475569' }}>
            Sin liquidaciones aún...
          </div>
        ) : (
          liquidations.map((liq, i) => {
            const isNew = i === 0
            const isLiqLong = liq.side === 'SELL'
            const sideLabel = isLiqLong ? 'LIQ LONG' : 'LIQ SHORT'
            const sideColor = isLiqLong ? '#ef4444' : '#22c55e'
            const usdValue = (liq.price || 0) * (liq.quantity || 0)

            return (
              <div
                key={`${liq.timestamp}-${i}`}
                className={`grid font-mono text-sm px-2 py-1 ${isNew ? 'flash-new' : ''}`}
                style={{
                  gridTemplateColumns: '72px 1fr 1fr 96px 1fr',
                  backgroundColor: i % 2 === 1 ? '#1a2332' : 'transparent',
                  borderBottom: '1px solid #131e2e',
                }}
              >
                <span style={{ color: '#94a3b8' }}>{formatTimeMs(liq.timestamp)}</span>
                <span style={{ color: '#e2e8f0' }}>{formatNumber(liq.price, 2)}</span>
                <span style={{ color: '#e2e8f0' }}>{formatNumber(liq.quantity, 4)}</span>
                <span className="font-semibold" style={{ color: sideColor }}>{sideLabel}</span>
                <span style={{ color: '#e2e8f0' }}>{formatUSD(usdValue)}</span>
              </div>
            )
          })
        )}
      </div>
    </div>
  )
}

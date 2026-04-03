import { useState, useMemo } from 'react'
import useStore from '../hooks/useStore'
import { formatNumber, formatTimeMs } from '../utils/format'

// Thresholds disponibles para filtrar órdenes agresivas
const THRESHOLDS = [
  { label: '≥0.001', value: 0.001 },
  { label: '≥0.01', value: 0.01 },
  { label: '≥0.05', value: 0.05 },
  { label: '≥0.1', value: 0.1 },
  { label: '≥0.5', value: 0.5 },
  { label: '≥1.0', value: 1.0 },
]

export default function AggressiveOrders() {
  const orders = useStore((s) => s.aggressiveOrders)
  const [threshold, setThreshold] = useState(0.01)

  // Filtrar órdenes por threshold
  const filteredOrders = useMemo(() => {
    return orders.filter((o) => o.quantity >= threshold)
  }, [orders, threshold])

  return (
    <div
      className="rounded flex flex-col"
      style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b', height: '100%' }}
    >
      {/* Header con selector de threshold */}
      <div
        className="px-2 py-1.5 flex items-center gap-1 flex-shrink-0 flex-wrap"
        style={{ borderBottom: '1px solid #1e293b' }}
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#3b82f6' }} />
        <span className="text-xs font-semibold tracking-widest text-[#94a3b8]">
          ÓRDENES AGRESIVAS
        </span>

        {/* Selector de threshold */}
        <div className="flex items-center gap-0.5 ml-auto">
          {THRESHOLDS.map((t) => (
            <button
              key={t.value}
              onClick={() => setThreshold(t.value)}
              className="px-1 py-0.5 rounded transition-colors"
              style={{
                backgroundColor: threshold === t.value ? '#1e3a5f' : 'transparent',
                color: threshold === t.value ? '#60a5fa' : '#475569',
                border: `1px solid ${threshold === t.value ? '#2563eb' : '#1e293b'}`,
                cursor: 'pointer',
                fontSize: '9px',
                fontFamily: 'monospace',
              }}
            >
              {t.label}
            </button>
          ))}
        </div>
      </div>

      {/* Header tabla */}
      <div
        className="grid font-mono text-xs px-2 py-1 flex-shrink-0"
        style={{
          gridTemplateColumns: '65px 1fr 65px 55px 55px',
          borderBottom: '1px solid #1e293b',
          color: '#334155',
          fontSize: '9px',
          fontWeight: 700,
          letterSpacing: '0.06em',
        }}
      >
        <span className="text-right pr-1">HORA</span>
        <span className="text-center">PRECIO</span>
        <span className="text-center">BTC</span>
        <span className="text-center">SIDE</span>
        <span className="text-center">TIPO</span>
      </div>

      {/* Filas scrollables */}
      <div className="overflow-y-auto flex-1">
        {filteredOrders.length === 0 ? (
          <div className="flex items-center justify-center h-full text-sm" style={{ color: '#475569' }}>
            Sin órdenes ≥{threshold} BTC
          </div>
        ) : (
          filteredOrders.map((order, i) => {
            const isNew = i === 0
            const isBuy = order.side === 'BUY'
            const isWhale = order.type === 'WHALE'

            return (
              <div
                key={`${order.timestamp}-${i}`}
                className={`grid font-mono items-center ${isNew ? 'flash-new' : ''}`}
                style={{
                  gridTemplateColumns: '65px 1fr 65px 55px 55px',
                  borderBottom: '1px solid #0d1520',
                  backgroundColor: i % 2 === 1 ? '#1a2332' : 'transparent',
                  minHeight: '20px',
                  padding: '0 4px',
                }}
              >
                <span className="text-right pr-1" style={{ color: '#94a3b8', fontSize: '10px' }}>
                  {formatTimeMs(order.timestamp)}
                </span>
                <span className="text-center" style={{ color: '#e2e8f0', fontSize: '10px' }}>
                  {formatNumber(order.price, 2)}
                </span>
                <span
                  className="text-center font-semibold"
                  style={{
                    color: order.quantity >= 0.1 ? '#f59e0b' : '#e2e8f0',
                    fontSize: '10px',
                  }}
                >
                  {formatNumber(order.quantity, 4)}
                </span>
                <span className="text-center font-semibold" style={{ color: isBuy ? '#22c55e' : '#ef4444', fontSize: '10px' }}>
                  {order.side}
                </span>
                <span className="text-center font-semibold" style={{ color: isWhale ? '#f59e0b' : '#94a3b8', fontSize: '10px' }}>
                  {order.type || ''}
                </span>
              </div>
            )
          })
        )}
      </div>

      {/* Footer */}
      <div
        className="px-3 py-1.5 font-mono text-xs flex-shrink-0 flex justify-between items-center"
        style={{ borderTop: '1px solid #1e293b', color: '#94a3b8' }}
      >
        <span style={{ color: '#475569' }}>Mostrando: {filteredOrders.length}</span>
        <span style={{ color: '#475569' }}>Total: {orders.length}</span>
      </div>
    </div>
  )
}

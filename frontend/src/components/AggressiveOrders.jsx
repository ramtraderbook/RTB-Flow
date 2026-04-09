import { useState, useMemo } from 'react'
import useStore from '../hooks/useStore'
import { formatNumber, formatTimeMs } from '../utils/format'

// Thresholds disponibles para filtrar órdenes agresivas
const THRESHOLDS = [
  { label: '≥0.001', value: 0.001 },
  { label: '≥0.01',  value: 0.01  },
  { label: '≥0.05',  value: 0.05  },
  { label: '≥0.1',   value: 0.1   },
  { label: '≥0.5',   value: 0.5   },
  { label: '≥1.0',   value: 1.0   },
]

const WINDOWS = ['5m', '15m', '1h']

function regimeStyle(regime) {
  switch (regime) {
    case 'EXTREME':   return { color: '#ef4444', bg: 'rgba(239,68,68,0.15)',   label: 'EXTREMO'  }
    case 'HIGH':      return { color: '#f59e0b', bg: 'rgba(245,158,11,0.12)',  label: 'ALTO'     }
    case 'ABOVE_AVG': return { color: '#22d3ee', bg: 'rgba(34,211,238,0.10)', label: 'SOBRE AVG'}
    case 'NORMAL':    return { color: '#94a3b8', bg: 'transparent',            label: 'NORMAL'   }
    case 'LOW':       return { color: '#475569', bg: 'transparent',            label: 'BAJO'     }
    default:          return { color: '#334155', bg: 'transparent',            label: '—'        }
  }
}

function dominantStyle(dominant) {
  if (dominant === 'BUY')  return { color: '#22c55e', label: 'BUY ▲' }
  if (dominant === 'SELL') return { color: '#ef4444', label: 'SELL ▼' }
  return { color: '#475569', label: 'NEUTRO' }
}

function fmtPct(val) {
  if (val == null) return '—'
  return `P${Math.round(val)}`
}

function pctColor(val) {
  if (val == null) return '#475569'
  if (val >= 95) return '#ef4444'
  if (val >= 80) return '#f59e0b'
  if (val >= 60) return '#22d3ee'
  if (val >= 40) return '#94a3b8'
  return '#475569'
}

const TF_LABELS = { '5m': '5m', '15m': '15m', '1h': '1h' }

export default function AggressiveOrders() {
  const orders = useStore((s) => s.aggressiveOrders)
  const indicators = useStore((s) => s.indicators)
  const of = indicators?.orderflow || {}
  const [threshold, setThreshold] = useState(0.01)

  const filteredOrders = useMemo(
    () => orders.filter((o) => o.quantity >= threshold),
    [orders, threshold]
  )

  // Extraer percentile stats de cada ventana
  const pctStats = useMemo(() => {
    return WINDOWS.reduce((acc, tf) => {
      acc[tf] = of[`aggressive_percentile_${tf}`] || null
      return acc
    }, {})
  }, [of])

  const hasPercentileData = WINDOWS.some((tf) => pctStats[tf]?.total_whale_pct != null)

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
                color:            threshold === t.value ? '#60a5fa' : '#475569',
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

      {/* Header tabla de órdenes */}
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
            const isNew   = i === 0
            const isBuy   = order.side === 'BUY'
            const isWhale = order.type === 'WHALE' || order.category === 'WHALE'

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
                  style={{ color: order.quantity >= 0.1 ? '#f59e0b' : '#e2e8f0', fontSize: '10px' }}
                >
                  {formatNumber(order.quantity, 4)}
                </span>
                <span className="text-center font-semibold" style={{ color: isBuy ? '#22c55e' : '#ef4444', fontSize: '10px' }}>
                  {order.side}
                </span>
                <span className="text-center font-semibold" style={{ color: isWhale ? '#f59e0b' : '#94a3b8', fontSize: '10px' }}>
                  {order.type || order.category || ''}
                </span>
              </div>
            )
          })
        )}
      </div>

      {/* Footer conteo */}
      <div
        className="px-3 py-1 font-mono text-xs flex-shrink-0 flex justify-between items-center"
        style={{ borderTop: '1px solid #1e293b', color: '#94a3b8' }}
      >
        <span style={{ color: '#475569' }}>Mostrando: {filteredOrders.length}</span>
        <span style={{ color: '#475569' }}>Total: {orders.length}</span>
      </div>

      {/* ── Panel de Percentiles ─────────────────────────────────── */}
      <div
        className="flex-shrink-0"
        style={{ borderTop: '2px solid #1e3a5f' }}
      >
        {/* Header percentiles */}
        <div
          className="px-2 py-1 flex items-center gap-2"
          style={{ borderBottom: '1px solid #1e293b' }}
        >
          <div className="w-1 h-3 rounded" style={{ backgroundColor: '#f59e0b' }} />
          <span style={{ color: '#64748b', fontSize: '9px', fontWeight: 700, letterSpacing: '0.08em' }}>
            ACTIVIDAD WHALE — PERCENTILES
          </span>
        </div>

        {!hasPercentileData ? (
          <div
            className="px-3 py-2 text-center"
            style={{ color: '#334155', fontSize: '9px', fontStyle: 'italic' }}
          >
            Acumulando historial (mín. 5 barras)...
          </div>
        ) : (
          <>
            {/* Column headers */}
            <div
              className="grid px-2 py-0.5 font-mono"
              style={{
                gridTemplateColumns: '30px 38px 38px 38px 50px 44px',
                color: '#334155',
                fontSize: '8px',
                fontWeight: 700,
                letterSpacing: '0.05em',
                borderBottom: '1px solid #0d1520',
              }}
            >
              <span>VNT</span>
              <span className="text-center">🐳 B</span>
              <span className="text-center">🐳 S</span>
              <span className="text-center">TOT</span>
              <span className="text-center">Régimen</span>
              <span className="text-center">Sesgo</span>
            </div>

            {/* Rows por ventana */}
            {WINDOWS.map((tf, i) => {
              const stats = pctStats[tf]
              if (!stats) return null

              const totalPct = stats.total_whale_pct
              const regime   = regimeStyle(stats.regime)
              const dominant = dominantStyle(stats.dominant)

              return (
                <div
                  key={tf}
                  className="grid px-2 py-0.5 font-mono items-center"
                  style={{
                    gridTemplateColumns: '30px 38px 38px 38px 50px 44px',
                    backgroundColor: i % 2 === 1 ? 'rgba(30,41,59,0.3)' : 'transparent',
                    borderBottom: '1px solid #0d1520',
                    fontSize: '10px',
                  }}
                >
                  {/* Ventana */}
                  <span style={{ color: '#64748b', fontWeight: 600 }}>{TF_LABELS[tf]}</span>

                  {/* Whale BUY percentile */}
                  <span className="text-center" style={{ color: pctColor(stats.whale_buy_pct), fontWeight: 600 }}>
                    {fmtPct(stats.whale_buy_pct)}
                  </span>

                  {/* Whale SELL percentile */}
                  <span className="text-center" style={{ color: pctColor(stats.whale_sell_pct), fontWeight: 600 }}>
                    {fmtPct(stats.whale_sell_pct)}
                  </span>

                  {/* Total whale percentile */}
                  <span className="text-center" style={{ color: pctColor(totalPct), fontWeight: 700 }}>
                    {fmtPct(totalPct)}
                  </span>

                  {/* Régimen */}
                  <div className="flex justify-center">
                    {stats.regime ? (
                      <span
                        style={{
                          color: regime.color,
                          backgroundColor: regime.bg,
                          borderRadius: '3px',
                          padding: '0px 4px',
                          fontSize: '8px',
                          fontWeight: 700,
                        }}
                      >
                        {regime.label}
                      </span>
                    ) : (
                      <span style={{ color: '#334155' }}>—</span>
                    )}
                  </div>

                  {/* Sesgo dominante */}
                  <span className="text-center" style={{ color: dominant.color, fontWeight: 700, fontSize: '9px' }}>
                    {dominant.label}
                  </span>
                </div>
              )
            })}

            {/* Sub-fila detalle: conteo actual de whales */}
            {WINDOWS.map((tf) => {
              const stats = pctStats[tf]
              if (!stats || stats.total_whale_pct == null) return null
              const wB = stats.whale_buy_now  ?? 0
              const wS = stats.whale_sell_now ?? 0
              const vB = stats.whale_vol_buy  ?? 0
              const vS = stats.whale_vol_sell ?? 0
              if (wB === 0 && wS === 0) return null
              return (
                <div
                  key={`detail-${tf}`}
                  className="px-2 pb-0.5 font-mono"
                  style={{ fontSize: '8px', color: '#475569', borderBottom: '1px solid #0d1520' }}
                >
                  <span style={{ color: '#334155' }}>{tf} →</span>{' '}
                  <span style={{ color: '#22c55e' }}>🐳{wB} ({vB.toFixed(1)} BTC)</span>
                  {' '}
                  <span style={{ color: '#ef4444' }}>🐳{wS} ({vS.toFixed(1)} BTC)</span>
                </div>
              )
            })}
          </>
        )}
      </div>
    </div>
  )
}

import { useState, useMemo, useRef } from 'react'
import { createPortal } from 'react-dom'
import { useVirtualizer } from '@tanstack/react-virtual'
import useStore from '../hooks/useStore'
import useUiStore from '../stores/uiStore'
import DataAgeBadge from './DataAgeBadge'
import { formatNumber, formatTimeMs } from '../utils/format'

const THRESHOLDS = [
  { label: '≥0.01',  value: 0.01  },
  { label: '≥0.05',  value: 0.05  },
  { label: '≥0.1',   value: 0.1   },
  { label: '≥0.5',   value: 0.5   },
  { label: '≥1.0',   value: 1.0   },
]

// ─── Tooltip content ──────────────────────────────────────────────────────────

const TOOLTIP_SIDE = (
  <div>
    <div style={{ color: '#3b82f6', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      SIDE — Dirección de la orden
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['BUY',  '#22c55e', 'Orden agresiva compradora — toma liquidez del ask.'],
          ['SELL', '#ef4444', 'Orden agresiva vendedora — toma liquidez del bid.'],
        ].map(([range, color, desc]) => (
          <tr key={range} style={{ borderBottom: '1px solid #1e293b' }}>
            <td style={{ color, fontWeight: 700, paddingRight: 8, paddingTop: 3, paddingBottom: 3, whiteSpace: 'nowrap' }}>{range}</td>
            <td style={{ color: '#cbd5e1' }}>{desc}</td>
          </tr>
        ))}
      </tbody>
    </table>
  </div>
)

const TOOLTIP_TIPO = (
  <div>
    <div style={{ color: '#3b82f6', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      TIPO — Clasificación por tamaño
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['WHALE', '#f59e0b', '≥ 0.1 BTC — Orden institucional grande.'],
          ['LARGE', '#94a3b8', '≥ 0.01 BTC — Orden de tamaño relevante.'],
        ].map(([range, color, desc]) => (
          <tr key={range} style={{ borderBottom: '1px solid #1e293b' }}>
            <td style={{ color, fontWeight: 700, paddingRight: 8, paddingTop: 3, paddingBottom: 3, whiteSpace: 'nowrap' }}>{range}</td>
            <td style={{ color: '#cbd5e1' }}>{desc}</td>
          </tr>
        ))}
      </tbody>
    </table>
    <div style={{ marginTop: 8, padding: '5px 7px', backgroundColor: '#081120', borderRadius: 4, borderLeft: '2px solid #1e3a5f' }}>
      <div style={{ color: '#7a9bbf', fontSize: '0.6rem', fontStyle: 'italic' }}>
        BTC en amarillo = orden ≥ 0.1 BTC (whale). El filtro del header controla el mínimo visible.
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
      <span style={{ borderBottom: '1px dashed #334155', paddingBottom: 1 }}>{label}</span>
      {visible && createPortal(
        <div style={{
          position: 'absolute',
          top: coords.top,
          left: coords.left,
          zIndex: 99999,
          backgroundColor: '#0f1b2d',
          border: '1px solid #1e3a5f',
          borderRadius: 6,
          padding: '10px 12px',
          width: 310,
          boxShadow: '0 8px 32px rgba(0,0,0,0.8)',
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

/**
 * Props:
 *   defaultThreshold  — valor inicial del filtro (default 0.01)
 *   showSelector      — mostrar botones de threshold predefinidos (default true)
 *   showInput         — mostrar input numérico editable (default false; se activa automáticamente si !showSelector)
 *   storeKey          — qué array del store usar: 'aggressiveOrders' | 'whaleOrders' (default 'aggressiveOrders')
 *   title             — título del panel (default "ÓRDENES AGRESIVAS")
 */
export default function AggressiveOrders({
  defaultThreshold = 0.01,
  showSelector = true,
  showInput = false,
  storeKey = 'aggressiveOrders',
  title = 'ÓRDENES AGRESIVAS',
}) {
  const orders = useStore((s) => s[storeKey])
  const [threshold, setThreshold] = useState(defaultThreshold)
  const [inputValue, setInputValue] = useState(String(defaultThreshold))

  // Pausa del tape (UI-only): al pausar, congelamos el último snapshot de
  // órdenes. El store sigue acumulando por debajo; solo se congela el render.
  const tapePaused = useUiStore((s) => s.tapePaused)
  const frozenRef = useRef(orders)
  if (!tapePaused) frozenRef.current = orders
  const sourceOrders = tapePaused ? frozenRef.current : orders

  // Determina si mostrar input editable: explícito o automático si !showSelector
  const renderInput = showInput || !showSelector

  const handleInputChange = (e) => {
    setInputValue(e.target.value)
  }

  const handleInputCommit = () => {
    const parsed = parseFloat(inputValue.replace(',', '.'))
    if (!isNaN(parsed) && parsed > 0) {
      setThreshold(parsed)
      setInputValue(String(parsed))
    } else {
      setInputValue(String(threshold))
    }
  }

  const handleInputKeyDown = (e) => {
    if (e.key === 'Enter') e.target.blur()
    if (e.key === 'Escape') {
      setInputValue(String(threshold))
      e.target.blur()
    }
  }

  const filteredOrders = useMemo(
    () => sourceOrders.filter((o) => o.quantity >= threshold),
    [sourceOrders, threshold]
  )

  // Virtualización del tape: solo se renderizan las filas visibles + overscan,
  // así una lista de hasta 200 órdenes no monta 200 nodos por cada update de
  // alta frecuencia (solo ~visibles). Alturas medidas dinámicamente.
  const scrollRef = useRef(null)
  const rowVirtualizer = useVirtualizer({
    count: filteredOrders.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 20,
    overscan: 10,
  })

  return (
    <div
      className="rounded flex flex-col"
      style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b', height: '100%' }}
    >
      {/* Header */}
      <div
        className="px-2 py-1.5 flex items-center gap-1 flex-shrink-0 flex-wrap"
        style={{ borderBottom: '1px solid #1e293b' }}
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#3b82f6' }} />
        <span className="text-xs font-semibold tracking-widest text-[#94a3b8]">
          {title}
        </span>
        {tapePaused && (
          <span
            className="font-mono rounded"
            style={{ fontSize: '8px', fontWeight: 700, letterSpacing: '0.05em', color: '#f59e0b', backgroundColor: 'rgba(245,158,11,0.12)', padding: '1px 4px' }}
          >
            ⏸ PAUSED
          </span>
        )}

        {showSelector && (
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
        )}

        {!showSelector && !renderInput && (
          <span className="ml-auto font-mono" style={{ color: '#475569', fontSize: '9px' }}>
            ≥{defaultThreshold} BTC
          </span>
        )}

        {renderInput && (
          <div className="flex items-center gap-1 ml-auto">
            <span style={{ color: '#475569', fontSize: '9px', fontFamily: 'monospace' }}>≥</span>
            <input
              type="text"
              inputMode="decimal"
              value={inputValue}
              onChange={handleInputChange}
              onBlur={handleInputCommit}
              onKeyDown={handleInputKeyDown}
              style={{
                width: '48px',
                backgroundColor: '#0d1520',
                border: '1px solid #2563eb',
                borderRadius: 3,
                color: '#60a5fa',
                fontSize: '9px',
                fontFamily: 'monospace',
                padding: '1px 4px',
                textAlign: 'right',
                outline: 'none',
              }}
            />
            <span style={{ color: '#475569', fontSize: '9px', fontFamily: 'monospace' }}>BTC</span>
          </div>
        )}
      </div>

      {/* Column headers */}
      <div
        className="grid font-mono flex-shrink-0 px-2 py-1"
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
        <span className="text-center">
          <ColumnTooltip label="SIDE" content={TOOLTIP_SIDE} align="right" />
        </span>
        <span className="text-center">
          <ColumnTooltip label="TIPO" content={TOOLTIP_TIPO} align="right" />
        </span>
      </div>

      {/* Rows (virtualizadas) */}
      <div ref={scrollRef} className="overflow-y-auto flex-1">
        {filteredOrders.length === 0 ? (
          <div className="flex items-center justify-center h-full text-sm" style={{ color: '#475569' }}>
            Sin órdenes ≥{threshold} BTC
          </div>
        ) : (
          <div style={{ height: rowVirtualizer.getTotalSize(), position: 'relative', width: '100%' }}>
            {rowVirtualizer.getVirtualItems().map((vi) => {
              const i = vi.index
              const order = filteredOrders[i]
              const isNew   = i === 0
              const isBuy   = order.side === 'BUY'
              const isWhale = order.type === 'WHALE' || order.category === 'WHALE'

              return (
                <div
                  key={order._seq ?? `${order.timestamp}-${order.price}`}
                  data-index={i}
                  ref={rowVirtualizer.measureElement}
                  className={`grid font-mono items-center ${isNew ? 'flash-new' : ''}`}
                  style={{
                    position: 'absolute',
                    top: 0,
                    left: 0,
                    width: '100%',
                    transform: `translateY(${vi.start}px)`,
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
            })}
          </div>
        )}
      </div>

      {/* Footer */}
      <div
        className="px-3 py-1 font-mono text-xs flex-shrink-0 flex justify-between items-center"
        style={{ borderTop: '1px solid #1e293b', color: '#94a3b8' }}
      >
        <span style={{ color: '#475569' }}>Mostrando: {filteredOrders.length}</span>
        <DataAgeBadge timestamp={orders[0]?.timestamp} />
        <span style={{ color: '#475569' }}>Total: {orders.length}</span>
      </div>
    </div>
  )
}

import { useRef } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import useStore from '../hooks/useStore'
import { formatNumber, formatUSD, formatTimeMs } from '../utils/format'
import InfoTooltip from './InfoTooltip'
import DataAgeBadge from './DataAgeBadge'

const GREEN = '#22c55e'
const RED = '#ef4444'
const YELLOW = '#f59e0b'
const BLUE = '#3b82f6'
const GRAY = '#94a3b8'
const BORDER = '#1e293b'
const BG = '#111827'
const BG_ALT = '#1a2332'

const TOOLTIP_RAW_LIQUIDATIONS = (
  <div>
    <div style={{ color: RED, fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      RAW LIQUIDATIONS — Tape crudo
    </div>
    <div style={{ color: GRAY, marginBottom: 8, fontSize: '0.65rem' }}>
      Lista eventos individuales de liquidación. Sirve para ver shock inmediato, no para decidir dirección aislada.
    </div>
    <div style={{ display: 'grid', gap: 5, color: '#cbd5e1', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: RED, fontWeight: 700 }}>LONG LIQ</span> = longs forzados a cerrar; venta agresiva.</div>
      <div><span style={{ color: GREEN, fontWeight: 700 }}>SHORT LIQ</span> = shorts forzados a cerrar; compra agresiva.</div>
      <div><span style={{ color: BLUE, fontWeight: 700 }}>LIVE TAPE</span> = baseline maduro; lectura más confiable.</div>
      <div><span style={{ color: YELLOW, fontWeight: 700 }}>BASELINE BUILDING</span> = todavía calibrando historial.</div>
      <div><span style={{ color: RED, fontWeight: 700 }}>CASCADE</span> = múltiples liquidaciones en poco tiempo; riesgo de aceleración.</div>
    </div>
  </div>
)

function Badge({ label, color, bg }) {
  return (
    <span
      className="inline-flex items-center rounded px-2 py-0.5 text-[10px] font-semibold tracking-wide"
      style={{ color, backgroundColor: bg || `${color}20` }}
    >
      {label}
    </span>
  )
}

function summaryStyle(readiness) {
  if (readiness === 'mature') return { color: BLUE, bg: '#3b82f620', label: 'LIVE TAPE' }
  if (readiness === 'preliminary') return { color: YELLOW, bg: '#f59e0b20', label: 'BASELINE BUILDING' }
  if (readiness === 'warming_up') return { color: GRAY, bg: '#94a3b820', label: 'WARM-UP' }
  return { color: GRAY, bg: '#94a3b820', label: 'WARM-UP' }
}

function headerBadgeStyle(liquidationCount, readiness) {
  if (liquidationCount <= 0) return { color: GRAY, bg: '#94a3b820', label: 'NO EVENTS' }
  if (readiness === 'mature') return { color: BLUE, bg: '#3b82f620', label: 'LIVE TAPE' }
  if (readiness === 'preliminary') return { color: YELLOW, bg: '#f59e0b20', label: 'BASELINE BUILDING' }
  return { color: GRAY, bg: '#94a3b820', label: 'WARM-UP' }
}

export default function LiquidationsTable() {
  const liquidations = useStore((s) => s.liquidations)
  const liquidationSummary = useStore((s) => s.liquidationSummary)

  const latest = liquidations[0]
  const cascadeActive = latest?.cascade_active
  const summaryBadge = headerBadgeStyle(
    liquidations.length,
    liquidationSummary?.readiness || latest?.summary_readiness || 'warming_up',
  )

  // Virtualización del tape de liquidaciones (hasta 100 eventos). Alturas
  // variables por wrap de badges → medición dinámica con measureElement.
  const scrollRef = useRef(null)
  const rowVirtualizer = useVirtualizer({
    count: liquidations.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 30,
    overscan: 8,
  })

  return (
    <div className="rounded flex flex-col" style={{ backgroundColor: BG, border: `1px solid ${BORDER}` }}>
      <div className="px-4 py-2 flex items-center gap-2 flex-shrink-0" style={{ borderBottom: `1px solid ${BORDER}` }}>
        <div className="w-1 h-4 rounded" style={{ backgroundColor: RED }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">RAW LIQUIDATIONS</span>
        <span className="text-[10px]" style={{ color: GRAY }}>
          <InfoTooltip label="?" content={TOOLTIP_RAW_LIQUIDATIONS} align="left" />
        </span>
        <Badge label={summaryBadge.label} color={summaryBadge.color} bg={summaryBadge.bg} />
        {cascadeActive && (
          <Badge
            label={`CASCADE ${latest.cascade_direction || ''}`.trim()}
            color={RED}
            bg="#ef444420"
          />
        )}
        <span className="ml-auto flex items-center gap-2">
          <DataAgeBadge timestamp={latest?.timestamp} />
          <span className="font-mono text-sm" style={{ color: GRAY }}>
            {liquidations.length}
          </span>
        </span>
      </div>

      <div
        className="grid font-mono text-[10px] px-2 py-1 flex-shrink-0 uppercase tracking-wider"
        style={{
          gridTemplateColumns: '64px 84px 74px 74px 92px 94px 74px',
          borderBottom: `1px solid ${BORDER}`,
          color: '#475569',
        }}
      >
        <span>Time</span>
        <span className="text-right">Price</span>
        <span className="text-right">BTC</span>
        <span className="text-right">USD</span>
        <span className="text-center">Type</span>
        <span className="text-center">State</span>
        <span className="text-center">Events</span>
      </div>

      <div ref={scrollRef} className="overflow-y-auto" style={{ maxHeight: '240px' }}>
        {liquidations.length === 0 ? (
          <div className="p-4 text-center text-sm" style={{ color: GRAY }}>
            NO EVENTS
          </div>
        ) : (
          <div style={{ height: rowVirtualizer.getTotalSize(), position: 'relative', width: '100%' }}>
            {rowVirtualizer.getVirtualItems().map((vi) => {
              const i = vi.index
              const liq = liquidations[i]
              const isNew = i === 0
              const isLongLiq = (liq.liq_type || (liq.side === 'SELL' ? 'LONG' : 'SHORT')) === 'LONG'
              const sideColor = isLongLiq ? RED : GREEN
              const sideBg = isLongLiq ? '#ef444420' : '#22c55e20'
              const sideLabel = liq.side || (isLongLiq ? 'SELL' : 'BUY')
              const typeLabel = isLongLiq ? 'LONG LIQ' : 'SHORT LIQ'
              const rowReadiness = liq.summary_readiness || liq.readiness || liquidationSummary?.readiness || 'warming_up'
              const rowSummaryBadge = summaryStyle(rowReadiness)
              return (
                <div
                  key={liq._seq ?? `${liq.timestamp}-${liq.price}`}
                  data-index={i}
                  ref={rowVirtualizer.measureElement}
                  className={`grid font-mono text-[11px] px-2 py-1 items-center ${isNew ? 'flash-new' : ''}`}
                  style={{
                    position: 'absolute',
                    top: 0,
                    left: 0,
                    width: '100%',
                    transform: `translateY(${vi.start}px)`,
                    gridTemplateColumns: '64px 84px 74px 74px 92px 94px 74px',
                    backgroundColor: i % 2 === 1 ? BG_ALT : 'transparent',
                    borderBottom: `1px solid #131e2e`,
                  }}
                >
                  <span style={{ color: GRAY }}>{formatTimeMs(liq.timestamp)}</span>
                  <span className="text-right" style={{ color: '#e2e8f0' }}>{formatNumber(liq.price, 2)}</span>
                  <span className="text-right" style={{ color: '#e2e8f0' }}>{formatNumber(liq.quantity, 4)}</span>
                  <span className="text-right" style={{ color: '#e2e8f0' }}>{formatUSD(liq.value_usd || (liq.price || 0) * (liq.quantity || 0))}</span>
                  <div className="flex justify-center">
                    <Badge label={sideLabel} color={sideColor} bg={sideBg} />
                  </div>
                  <div className="flex justify-center gap-1 flex-wrap">
                    <Badge label={typeLabel} color={GRAY} bg="#94a3b820" />
                    <Badge label={rowSummaryBadge.label} color={rowSummaryBadge.color} bg={rowSummaryBadge.bg} />
                    {liq.cascade_active && <Badge label="CASCADE" color={RED} bg="#ef444420" />}
                  </div>
                  <div className="flex justify-center">
                    <span className="text-[10px] uppercase tracking-wider" style={{ color: GRAY }}>
                      {liq.summary_total_count || liq.total_count || 0} events
                    </span>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}

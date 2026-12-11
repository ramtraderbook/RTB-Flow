/**
 * VirtualizedTradesTable — Tabla virtualizada de trades de una estrategia.
 *
 * Props:
 *   trades          — array de TradeRow
 *   total           — total de trades (para el footer)
 *   loading         — boolean
 *   hasMore         — boolean
 *   sort            — { field, order }
 *   setSort         — (key) => void
 *   loadMore        — () => void
 *   onSelectTrade   — opcional (trade) => void
 */

import { useRef, useEffect, useCallback } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { formatPrice, formatPnl, formatPct, formatTimestamp, formatDuration } from '../../utils/formatNumber'
import { formatNumber } from '../../utils/formatNumber'

// ── Helpers ────────────────────────────────────────────────────────────────────

const dirColor = (d: any) => d === 'LONG' ? '#22c55e' : d === 'SHORT' ? '#ef4444' : '#94a3b8'
const pnlColor = (v: any) => v == null ? '#94a3b8' : v > 0 ? '#22c55e' : v < 0 ? '#ef4444' : '#94a3b8'
const reasonColor = (r: any) => {
  if (!r) return '#94a3b8'
  if (r.includes('take_profit')) return '#22c55e'
  if (r.includes('stop') || r.includes('loss')) return '#ef4444'
  if (r.includes('trail')) return '#22d3ee'
  if (r.includes('context') || r.includes('exhaustion') || r.includes('max_hold')) return '#f59e0b'
  if (r.includes('breakeven')) return '#94a3b8'
  return '#a78bfa'
}
// ── Columnas ──────────────────────────────────────────────────────────────────

const COLUMNS = [
  { key: 'trade_idx',         label: '#',          sortable: true,  width: 42,  align: 'center' },
  { key: 'direction',         label: 'DIR',        sortable: false, width: 46,  align: 'center' },
  { key: 'entry_time',        label: 'ENTRADA',    sortable: true,  width: 140, align: 'left' },
  { key: 'entry_price',       label: 'ENTRY $',    sortable: false, width: 90,  align: 'right' },
  { key: 'exit_time',         label: 'SALIDA',     sortable: true,  width: 140, align: 'left' },
  { key: 'exit_price',        label: 'EXIT $',     sortable: false, width: 90,  align: 'right' },
  { key: 'duration_seconds',  label: 'DUR',        sortable: true,  width: 70,  align: 'right' },
  { key: 'pnl_net',           label: 'PnL NETO',   sortable: true,  width: 90,  align: 'right' },
  { key: 'pnl_pct',           label: 'PnL %',      sortable: true,  width: 72,  align: 'right' },
  { key: 'exit_reason',       label: 'RAZÓN SALIDA', sortable: false, width: 110, align: 'left' },
]

const ROW_H = 28
const OVERSCAN = 10
const SCROLL_MAX_H = 264
// Generator --muted. Inactive #6b7280/#4b5563 fail 4.5:1 on navy #0B1026 and deep #121A3A.
const CHROME = '#A7B3D0'

// ── Estilos ───────────────────────────────────────────────────────────────────

const GRID_TEMPLATE = COLUMNS.map((c) => `${c.width}px`).join(' ')
const MIN_WIDTH = COLUMNS.reduce((sum, c) => sum + c.width, 0)

const S: Record<string, any> = {
  container: {
    position: 'relative',
    width: '100%',
  },
  scrollBox: {
    maxHeight: SCROLL_MAX_H,
    overflowY: 'auto',
    overflowX: 'auto',
    position: 'relative',
  },
  inner: {
    minWidth: MIN_WIDTH,
    fontFamily: 'monospace',
    fontSize: 11,
  },
  headerRow: {
    display: 'grid',
    gridTemplateColumns: GRID_TEMPLATE,
    position: 'sticky',
    top: 0,
    zIndex: 10,
    background: '#0f172a',
  },
  th: (active, sortable, align) => ({
    padding: '2px 4px',
    textAlign: align,
    color: active ? '#93c5fd' : CHROME,
    fontWeight: active ? 'bold' : 'normal',
    cursor: sortable ? 'pointer' : 'default',
    userSelect: 'none',
    whiteSpace: 'nowrap',
    fontSize: 10,
  }),
  tBody: (totalH) => ({
    height: totalH,
    position: 'relative',
  }),
  row: (isOdd, clickable) => ({
    position: 'absolute',
    left: 0,
    right: 0,
    height: ROW_H,
    display: 'grid',
    gridTemplateColumns: GRID_TEMPLATE,
    background: isOdd ? '#0d1117' : 'transparent',
    borderBottom: '1px solid #1e293b22',
    cursor: clickable ? 'pointer' : 'default',
  }),
  td: (align = 'left') => ({
    padding: '1px 4px',
    color: '#e5e7eb',
    display: 'flex',
    alignItems: 'center',
    justifyContent: align === 'right' ? 'flex-end' : align === 'center' ? 'center' : 'flex-start',
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap',
    fontSize: 11,
  }),
  emptyMsg: {
    padding: '8px 0',
    textAlign: 'center',
    color: CHROME,
    fontFamily: 'monospace',
    fontSize: 12,
  },
  loader: {
    padding: '4px 0',
    textAlign: 'center',
    color: CHROME,
    fontFamily: 'monospace',
    fontSize: 11,
  },
  chevron: (active) => ({
    display: 'inline-block',
    marginLeft: 3,
    color: active ? '#93c5fd' : CHROME,
    fontSize: 9,
  }),
}

// ── Formateo de celda por columna ─────────────────────────────────────────────

function renderCell(col: any, trade: any) {
  switch (col.key) {
    case 'trade_idx':
      return <span style={{ color: CHROME }}>{trade.trade_idx ?? '—'}</span>
    case 'direction':
      return (
        <span style={{
          color: dirColor(trade.direction),
          fontWeight: 'bold',
          fontSize: 10,
          background: `${dirColor(trade.direction)}18`,
          padding: '1px 4px',
          borderRadius: 3,
        }}>
          {trade.direction || '—'}
        </span>
      )
    case 'entry_time':
      return <span style={{ color: '#93c5fd' }}>{formatTimestamp(trade.entry_time)}</span>
    case 'entry_price':
      return <span style={{ fontVariantNumeric: 'tabular-nums' }}>{formatPrice(trade.entry_price)}</span>
    case 'exit_time':
      return <span style={{ color: '#a5b4fc' }}>{formatTimestamp(trade.exit_time)}</span>
    case 'exit_price':
      return <span style={{ fontVariantNumeric: 'tabular-nums' }}>{formatPrice(trade.exit_price)}</span>
    case 'duration_seconds':
      return <span>{formatDuration(trade.duration_seconds)}</span>
    case 'pnl_net':
      return (
        <span style={{ color: pnlColor(trade.pnl_net), fontVariantNumeric: 'tabular-nums' }}>
          {formatPnl(trade.pnl_net)}
        </span>
      )
    case 'pnl_pct':
      return (
        <span style={{ color: pnlColor(trade.pnl_pct), fontVariantNumeric: 'tabular-nums' }}>
          {formatPct(trade.pnl_pct)}
        </span>
      )
    case 'exit_reason':
      return (
        <span
          style={{
            color: reasonColor(trade.exit_reason),
            background: `${reasonColor(trade.exit_reason)}18`,
            borderRadius: 3,
            padding: '1px 4px',
            fontSize: 10,
          }}
          title={trade.exit_reason}
        >
          {trade.exit_reason || '—'}
        </span>
      )
    default:
      return '—'
  }
}

// ── Componente ────────────────────────────────────────────────────────────────

interface VirtualizedTradesTableProps {
  trades: any[]
  total?: any
  loading?: any
  hasMore?: any
  sort: any
  setSort: any
  loadMore: any
  onSelectTrade?: any
}

export default function VirtualizedTradesTable({
  trades,
  total,
  loading,
  hasMore,
  sort,
  setSort,
  loadMore,
  onSelectTrade,
}: VirtualizedTradesTableProps) {
  const parentRef = useRef<any>(null)
  const sentinelRef = useRef<any>(null)

  const rowVirtualizer = useVirtualizer({
    count: trades.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => ROW_H,
    overscan: OVERSCAN,
  })

  // IntersectionObserver sentinel → loadMore
  const loadMoreStable = useCallback(() => {
    if (hasMore && !loading) loadMore()
  }, [hasMore, loading, loadMore])

  useEffect(() => {
    const sentinel = sentinelRef.current
    if (!sentinel) return
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0].isIntersecting) loadMoreStable()
      },
      { root: parentRef.current, threshold: 0.1 }
    )
    observer.observe(sentinel)
    return () => observer.disconnect()
  }, [loadMoreStable])

  if (!loading && trades.length === 0) {
    return <div style={S.emptyMsg}>No hay trades para los filtros seleccionados.</div>
  }

  const totalSize = rowVirtualizer.getTotalSize()
  const virtualItems = rowVirtualizer.getVirtualItems()

  return (
    <div className="gen-trades-table" style={S.container}>
      <style>{".gen-trades-table :is(button,[role=\"button\"]):focus-visible{outline:2px solid #C4B5FD;outline-offset:1px}"}</style>
      <div ref={parentRef} style={S.scrollBox}>
        <div style={S.inner}>
          {/* Header row (sticky) — single grid */}
          <div className="border-b border-border" style={S.headerRow}>
            {COLUMNS.map((col) => {
              const isActive = sort.field === col.key
              const headerStyle = {
                ...S.th(isActive, col.sortable, col.align),
                background: 'transparent',
                border: 0,
                fontFamily: 'inherit',
                width: '100%',
              }
              const label = (
                <>
                  {col.label}
                  {col.sortable && (
                    <span aria-hidden="true" style={S.chevron(isActive)}>
                      {isActive ? (sort.order === 'asc' ? ' ▲' : ' ▼') : ' ⇅'}
                    </span>
                  )}
                </>
              )
              if (!col.sortable) {
                return <div key={col.key} style={headerStyle}>{label}</div>
              }
              const direction = !isActive ? 'sin ordenar' : sort.order === 'asc' ? 'orden ascendente' : 'orden descendente'
              return (
                <button
                  key={col.key}
                  type="button"
                  style={headerStyle}
                  aria-label={`${col.label}, ${direction}`}
                  onClick={() => setSort(col.key)}
                >
                  {label}
                </button>
              )
            })}
          </div>

          {/* Body — virtualized rows, same grid template as header */}
          <div style={S.tBody(totalSize)}>
            {virtualItems.map((virtualRow) => {
              const trade = trades[virtualRow.index]
              if (!trade) return null
              return (
                <div
                  key={trade.id ?? virtualRow.index}
                  role={onSelectTrade ? 'button' : undefined}
                  tabIndex={onSelectTrade ? 0 : undefined}
                  aria-label={onSelectTrade ? `Abrir operación ${trade.trade_idx ?? virtualRow.index + 1}` : undefined}
                  style={{
                    ...S.row(virtualRow.index % 2 === 1, !!onSelectTrade),
                    top: virtualRow.start,
                  }}
                  onClick={onSelectTrade ? () => onSelectTrade(trade) : undefined}
                  onKeyDown={onSelectTrade ? (event) => {
                    if (event.key === 'Enter' || event.key === ' ' || event.key === 'Spacebar') {
                      event.preventDefault()
                      onSelectTrade(trade)
                    }
                  } : undefined}
                >
                  {COLUMNS.map((col) => (
                    <div key={col.key} style={S.td(col.align)}>
                      {renderCell(col, trade)}
                    </div>
                  ))}
                </div>
              )
            })}
          </div>

          {/* Sentinel para IntersectionObserver */}
          {hasMore && (
            <div ref={sentinelRef} style={S.loader}>
              {loading ? 'Cargando más trades...' : ''}
            </div>
          )}

          {!hasMore && trades.length > 0 && (
            <div style={S.loader}>
              {formatNumber(trades.length, 0)} de {formatNumber(total, 0)} trades
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

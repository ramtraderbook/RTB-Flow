/**
 * TradesDetailTable — Virtualized full trade history table for the live panel.
 *
 * Props:
 *   trades — array of trade objects from snapshot.trade_history
 *
 * Features:
 *   - @tanstack/react-virtual for DOM efficiency on large trade lists
 *   - Client-side sort by any sortable column
 *   - Filter by exit_reason (multi-select dropdown)
 *   - Dark trading theme
 */
import { useState, useMemo, useRef, type CSSProperties } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { formatNumber } from '../../utils/format'
import { formatTimestamp, formatDuration, formatPnl, formatPct } from '../../utils/formatNumber'

// ── Helpers ────────────────────────────────────────────────────────────────────

const dirColor = (d) => {
  const s = (d || '').toUpperCase()
  return s === 'LONG' ? '#22c55e' : s === 'SHORT' ? '#f43f5e' : '#94a3b8'
}

const pnlColor = (v) => {
  if (v == null || isNaN(v)) return '#94a3b8'
  return v > 0 ? '#22c55e' : v < 0 ? '#f43f5e' : '#94a3b8'
}

export const reasonColor = (r) => {
  if (!r) return '#94a3b8'
  if (r.includes('take_profit')) return '#22c55e'
  // FIX 5: a trailing_stop is a terminal SL close, but it must read DISTINCT from a
  // hard stop_loss so the operator can tell a trailing stop-out from a hard SL.
  // Checked BEFORE the stop/loss branch (which would otherwise swallow 'trailing_stop'
  // via .includes('stop') and paint it red). Orange ≠ hard-SL red ≠ context amber.
  if (r.includes('trail')) return '#fb923c'
  if (r.includes('stop') || r.includes('loss')) return '#f43f5e'
  if (r.includes('context') || r.includes('exhaustion') || r.includes('max_hold')) return '#f59e0b'
  if (r.includes('breakeven')) return '#94a3b8'
  return '#a78bfa'
}

function fmtPrice(v) {
  if (v == null || isNaN(v)) return '—'
  return '$' + formatNumber(v, 2)
}

// ── Column definitions ─────────────────────────────────────────────────────────

const COLUMNS = [
  { key: 'id',                label: '#',        sortable: true,  width: 40,  align: 'center' },
  { key: 'direction',         label: 'DIR',      sortable: false, width: 48,  align: 'center' },
  { key: 'entry_time',        label: 'ENTRY',    sortable: true,  width: 130, align: 'left'   },
  { key: 'exit_time',         label: 'EXIT',     sortable: true,  width: 130, align: 'left'   },
  { key: 'entry_price',       label: 'ENTRY $',  sortable: false, width: 90,  align: 'right'  },
  { key: 'exit_price',        label: 'EXIT $',   sortable: false, width: 90,  align: 'right'  },
  { key: 'position_size_usdt',label: 'SIZE',     sortable: true,  width: 80,  align: 'right'  },
  { key: 'exit_reason',       label: 'REASON',   sortable: false, width: 110, align: 'left'   },
  { key: 'pnl_net',           label: 'PnL',      sortable: true,  width: 84,  align: 'right'  },
  { key: 'pnl_pct',           label: 'PnL %',    sortable: true,  width: 72,  align: 'right'  },
  { key: 'duration_seconds',  label: 'DUR',      sortable: true,  width: 70,  align: 'right'  },
  { key: 'max_adverse',       label: 'MAE',      sortable: true,  width: 74,  align: 'right'  },
  { key: 'max_favorable',     label: 'MFE',      sortable: true,  width: 74,  align: 'right'  },
  { key: 'convergence_score', label: 'CONV',     sortable: true,  width: 52,  align: 'center' },
  { key: 'market_mode',       label: 'MODE',     sortable: false, width: 90,  align: 'left'   },
]

const ROW_H = 34
const OVERSCAN = 12
const GRID = COLUMNS.map((c) => `${c.width}px`).join(' ')
const MIN_W = COLUMNS.reduce((a, c) => a + c.width, 0)

// ── Styles ─────────────────────────────────────────────────────────────────────

const S = {
  outer: { position: 'relative', width: '100%' } as CSSProperties,
  toolbar: {
    display: 'flex',
    gap: 8,
    alignItems: 'center',
    marginBottom: 6,
    fontFamily: 'monospace',
    fontSize: 11,
  } as CSSProperties,
  scrollBox: {
    height: 440,
    overflowY: 'auto',
    overflowX: 'auto',
  } as CSSProperties,
  inner: { minWidth: MIN_W, fontFamily: 'monospace', fontSize: 11 } as CSSProperties,
  header: {
    display: 'grid',
    gridTemplateColumns: GRID,
    position: 'sticky',
    top: 0,
    zIndex: 10,
    background: 'var(--color-panel)',
  } as CSSProperties,
  th: (active: any, sortable: any, align: any): CSSProperties => ({
    padding: '5px 6px',
    textAlign: align,
    color: active ? 'var(--color-focus-ring)' : 'var(--color-text-muted)',
    fontWeight: active ? 700 : 400,
    cursor: sortable ? 'pointer' : 'default',
    userSelect: 'none',
    whiteSpace: 'nowrap',
    fontSize: 10,
  }),
  body: (h: any): CSSProperties => ({ height: h, position: 'relative' }),
  row: (odd: any): CSSProperties => ({
    position: 'absolute',
    left: 0, right: 0,
    height: ROW_H,
    display: 'grid',
    gridTemplateColumns: GRID,
    background: odd ? 'var(--color-row-alt)' : 'transparent',
    borderBottom: '1px solid var(--color-border-row)',
  }),
  td: (align = 'left'): CSSProperties => ({
    padding: '4px 6px',
    display: 'flex',
    alignItems: 'center',
    justifyContent: align === 'right' ? 'flex-end' : align === 'center' ? 'center' : 'flex-start',
    overflow: 'hidden',
    whiteSpace: 'nowrap',
    fontSize: 11,
  }),
  empty: {
    padding: '32px 0',
    textAlign: 'center',
    color: 'var(--color-text-muted)',
    fontFamily: 'monospace',
    fontSize: 12,
  } as CSSProperties,
  footer: {
    padding: '6px 8px',
    color: 'var(--color-text-muted)',
    fontFamily: 'monospace',
    fontSize: 10,
    textAlign: 'center',
  } as CSSProperties,
  select: {
    background: 'var(--color-panel-alt)',
    borderRadius: 4,
    fontFamily: 'monospace',
    fontSize: 11,
    padding: '3px 6px',
    cursor: 'pointer',
  } as CSSProperties,
}

// ── Cell renderer ──────────────────────────────────────────────────────────────

function renderCell(col, t) {
  switch (col.key) {
    case 'id':
      return <span style={{ color: 'var(--color-text-muted)' }}>{t.id ?? '—'}</span>
    case 'direction': {
      const d = (t.direction || '').toUpperCase()
      return (
        <span style={{
          color: dirColor(d), fontWeight: 700, fontSize: 10,
          background: `${dirColor(d)}18`, padding: '1px 4px', borderRadius: 3,
        }}>{d || '—'}</span>
      )
    }
    case 'entry_time':
      return <span style={{ color: '#93c5fd' }}>{formatTimestamp(t.entry_time)}</span>
    case 'exit_time':
      return <span style={{ color: '#a5b4fc' }}>{formatTimestamp(t.exit_time)}</span>
    case 'entry_price':
      return <span>{fmtPrice(t.entry_price)}</span>
    case 'exit_price':
      return <span>{fmtPrice(t.exit_price)}</span>
    case 'position_size_usdt':
      return <span className="text-fg">{formatNumber(t.position_size_usdt, 2)}</span>
    case 'exit_reason':
      return (
        <span style={{
          color: reasonColor(t.exit_reason),
          background: `${reasonColor(t.exit_reason)}18`,
          borderRadius: 3, padding: '1px 4px', fontSize: 10,
        }} title={t.exit_reason}>
          {t.exit_reason || '—'}
        </span>
      )
    case 'pnl_net':
      return (
        <span style={{ color: pnlColor(t.pnl_net), fontVariantNumeric: 'tabular-nums' }}>
          {formatPnl(t.pnl_net)}
        </span>
      )
    case 'pnl_pct':
      return (
        <span style={{ color: pnlColor(t.pnl_pct), fontVariantNumeric: 'tabular-nums' }}>
          {formatPct(t.pnl_pct)}
        </span>
      )
    case 'duration_seconds':
      return <span className="text-fg-dim">{formatDuration(t.duration_seconds)}</span>
    case 'max_adverse':
      return <span style={{ color: t.max_adverse < 0 ? '#f43f5e' : '#94a3b8' }}>{formatPnl(t.max_adverse)}</span>
    case 'max_favorable':
      return <span style={{ color: t.max_favorable > 0 ? '#22c55e' : '#94a3b8' }}>{formatPnl(t.max_favorable)}</span>
    case 'convergence_score':
      return <span style={{ color: '#a78bfa', fontWeight: 600 }}>{t.convergence_score ?? '—'}</span>
    case 'market_mode':
      return <span style={{ color: 'var(--color-neutral)', fontSize: 10 }}>{t.market_mode || '—'}</span>
    default:
      return '—'
  }
}

// ── Sort logic ─────────────────────────────────────────────────────────────────

function sortTrades(trades, field, order) {
  if (!field) return trades
  return [...trades].sort((a, b) => {
    const av = a[field] ?? 0
    const bv = b[field] ?? 0
    const cmp = typeof av === 'string' ? av.localeCompare(bv) : av - bv
    return order === 'asc' ? cmp : -cmp
  })
}

// ── Component ──────────────────────────────────────────────────────────────────

export default function TradesDetailTable({
  trades = [],
  columns = COLUMNS,
  renderCell: renderCellProp = renderCell,
  showReasonFilter = true,
  showToolbar = true,
  showFooter = true,
  virtualized = true,
  spreadWidth = false,
  totalCount = undefined,
  emptyMessage = 'Todavía no hay trades',
}: any) {
  const [sortField, setSortField] = useState('id')
  const [sortOrder, setSortOrder] = useState('desc')
  const [reasonFilter, setReasonFilter] = useState('ALL')
  const parentRef = useRef(null)
  const cols = columns || COLUMNS
  const grid = cols.map((c) => (spreadWidth ? `minmax(${c.width}px, 1fr)` : `${c.width}px`)).join(' ')
  const minW = cols.reduce((a, c) => a + c.width, 0)

  // Collect unique exit reasons for filter
  const reasons = useMemo(() => {
    const set = new Set<string>()
    for (const t of trades as any[]) {
      if (t && t.exit_reason) set.add(String(t.exit_reason))
    }
    return ['ALL', ...Array.from(set).sort()]
  }, [trades])

  // Apply filter
  const filtered = useMemo(() => {
    if (!showReasonFilter || reasonFilter === 'ALL') return trades
    return trades.filter((t) => t.exit_reason === reasonFilter)
  }, [trades, reasonFilter, showReasonFilter])

  // Sort (default: newest first by id)
  const sorted = useMemo(
    () => sortTrades(filtered, sortField, sortOrder),
    [filtered, sortField, sortOrder],
  )

  const handleSort = (key) => {
    if (sortField === key) {
      setSortOrder((o) => (o === 'desc' ? 'asc' : 'desc'))
    } else {
      setSortField(key)
      setSortOrder('desc')
    }
  }

  const rowVirtualizer = useVirtualizer({
    count: virtualized ? sorted.length : 0,
    getScrollElement: () => parentRef.current,
    estimateSize: () => ROW_H,
    overscan: OVERSCAN,
  })

  const totalSize = rowVirtualizer.getTotalSize()
  const virtualItems = rowVirtualizer.getVirtualItems()

  return (
    <div style={S.outer}>
      {/* Toolbar */}
      {showToolbar && (
        <div style={S.toolbar}>
          {showReasonFilter && (
            <>
              <span style={{ color: 'var(--color-text-muted)' }}>REASON:</span>
              <select
                className="border border-border text-fg-dim"
                style={S.select}
                value={reasonFilter}
                onChange={(e) => setReasonFilter(e.target.value)}
              >
                {reasons.map((r) => (
                  <option key={r} value={r}>{r}</option>
                ))}
              </select>
            </>
          )}
          <span className="text-fg-muted" style={{ marginLeft: 'auto' }}>
            {sorted.length} / {totalCount ?? trades.length} trades
          </span>
        </div>
      )}

      <div ref={parentRef} style={S.scrollBox}>
        <div style={{ ...S.inner, minWidth: minW }}>
          {/* Header */}
          <div className="border-b border-border" style={{ ...S.header, gridTemplateColumns: grid }}>
            {cols.map((col) => {
              const active = sortField === col.key
              return (
                <div
                  key={col.key}
                  style={S.th(active, col.sortable, col.align)}
                  onClick={col.sortable ? () => handleSort(col.key) : undefined}
                >
                  {col.label}
                  {col.sortable && (
                    <span style={{ marginLeft: 3, fontSize: 9, color: active ? 'var(--color-focus-ring)' : 'var(--color-text-muted)' }}>
                      {active ? (sortOrder === 'asc' ? '▲' : '▼') : '⇅'}
                    </span>
                  )}
                </div>
              )
            })}
          </div>

          {sorted.length === 0 ? (
            <div style={S.empty}>{emptyMessage}</div>
          ) : virtualized ? (
            <div style={S.body(totalSize)}>
              {virtualItems.map((vr) => {
                const t = sorted[vr.index]
                if (!t) return null
                return (
                  <div
                    key={t.id ?? vr.index}
                    style={{ ...S.row(vr.index % 2 === 1), gridTemplateColumns: grid, top: vr.start }}
                  >
                    {cols.map((col) => (
                      <div key={col.key} style={S.td(col.align)}>
                        {renderCellProp(col, t)}
                      </div>
                    ))}
                  </div>
                )
              })}
            </div>
          ) : (
            <div>
              {sorted.map((t, index) => (
                <div
                  key={t.id ?? index}
                  style={{ ...S.row(index % 2 === 1), gridTemplateColumns: grid, position: 'relative', height: ROW_H }}
                >
                  {cols.map((col) => (
                    <div key={col.key} style={S.td(col.align)}>
                      {renderCellProp(col, t)}
                    </div>
                  ))}
                </div>
              ))}
            </div>
          )}

          {showFooter && sorted.length > 0 && (
            <div style={S.footer}>
              {sorted.length} trades shown
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

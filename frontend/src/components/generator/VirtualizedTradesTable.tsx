import { useRef, useEffect, useCallback, useState } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { formatNumber, formatPrice, formatPnl, formatPct, formatDuration } from '../../utils/formatNumber'

const baseColumns = [
  { key:'trade_idx', label:'#', sortable:true, width:48 },
  { key:'entry_time', label:'Entrada UTC', sortable:true, width:150 },
  { key:'exit_time', label:'Salida UTC', sortable:true, width:150 },
  { key:'direction', label:'DIR', width:55 },
  { key:'entry_price', label:'Entry $', width:100, numeric:true },
  { key:'exit_price', label:'Exit $', width:100, numeric:true },
  { key:'pnl_net', label:'PnL neto', sortable:true, width:100, numeric:true },
  { key:'pnl_pct', label:'PnL %', sortable:true, width:85, numeric:true },
  { key:'exit_reason', label:'Razón salida', width:140 },
  { key:'duration_seconds', label:'Duración', sortable:true, width:105, numeric:true },
]
const rowHeight = 28
function utc(value: any) {
  if (value == null || value === '') return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '—' : `${date.toISOString().slice(0, 19).replace('T', ' ')}`
}
function cell(key: string, trade: any) {
  switch (key) {
    case 'entry_time': case 'exit_time': return utc(trade[key])
    case 'entry_price': case 'exit_price': return formatPrice(trade[key])
    case 'pnl_net': return formatPnl(trade[key])
    case 'pnl_pct': return formatPct(trade[key])
    case 'duration_seconds': return formatDuration(trade[key])
    case 'quantity': return formatNumber(trade[key], 4)
    default: return trade[key] ?? '—'
  }
}
export default function VirtualizedTradesTable({ trades, total, loading, hasMore, sort, setSort, loadMore, onSelectTrade }: {trades:any[]; total?:any; loading?:any; hasMore?:any; sort:any; setSort:any; loadMore:any; onSelectTrade?:any}) {
  const parentRef = useRef<HTMLDivElement>(null)
  const sentinelRef = useRef<HTMLDivElement>(null)
  const [selected, setSelected] = useState<any>(null)
  const columns = trades.some(t => t.quantity != null) ? [...baseColumns, {key:'quantity',label:'Cantidad',width:100,numeric:true}] : baseColumns
  const grid = columns.map(c => `${c.width}px`).join(' ')
  const virtualizer = useVirtualizer({count:trades.length, getScrollElement:() => parentRef.current, estimateSize:() => rowHeight, overscan:10})
  const loadMoreStable = useCallback(() => { if (hasMore && !loading) loadMore() }, [hasMore, loading, loadMore])
  useEffect(() => {
    const sentinel = sentinelRef.current
    if (!sentinel) return
    const observer = new IntersectionObserver(entries => { if (entries[0].isIntersecting) loadMoreStable() }, {root:parentRef.current, threshold:0.1})
    observer.observe(sentinel)
    return () => observer.disconnect()
  }, [loadMoreStable])
  if (!loading && !trades.length) return <div style={{padding:24, color:'var(--color-text-secondary)'}}>No hay trades para los filtros seleccionados.</div>
  return <div ref={parentRef} style={{height:350, maxHeight:'50vh', overflow:'auto', position:'relative', fontSize:11, fontFamily:'monospace', fontVariantNumeric:'tabular-nums'}}>
    <div role="table" aria-label="Operaciones cerradas" style={{minWidth:columns.reduce((n,c)=>n+c.width,0)}}>
      <div role="row" style={{display:'grid', gridTemplateColumns:grid, position:'sticky',top:0,zIndex:1,background:'var(--color-surface-2)',borderBottom:'1px solid var(--color-border)'}}>{columns.map(col => <div role="columnheader" key={col.key} aria-sort={col.sortable ? (sort.field === col.key ? (sort.order === 'asc' ? 'ascending' : 'descending') : 'none') : undefined} style={{padding:'5px 6px',textAlign:col.numeric?'right':'left', color:'var(--color-text-secondary)'}}>{col.sortable ? <button type="button" onClick={() => setSort(col.key)} style={{background:'none',border:0,color:'inherit',font:'inherit',cursor:'pointer'}}>{col.label} {sort.field === col.key ? (sort.order === 'asc' ? '▲' : '▼') : '↕'}</button> : col.label}</div>)}</div>
      <div style={{height:virtualizer.getTotalSize(),position:'relative'}}>{virtualizer.getVirtualItems().map(row => { const trade=trades[row.index]; if (!trade) return null; const key=trade.id ?? row.index; return <div role="row" key={key} tabIndex={onSelectTrade ? 0 : undefined} aria-label={`Abrir operación ${trade.trade_idx ?? row.index + 1}`} onClick={() => {setSelected(key); onSelectTrade?.(trade)}} onKeyDown={e => {if(onSelectTrade && (e.key === 'Enter' || e.key === ' ')) {e.preventDefault(); setSelected(key); onSelectTrade(trade)}}} style={{position:'absolute',top:row.start,left:0,right:0,height:rowHeight,display:'grid',gridTemplateColumns:grid,background:selected === key ? 'var(--color-surface-3)' : row.index % 2 ? 'var(--color-row-alt)' : 'var(--color-panel)',borderBottom:'1px solid var(--color-border-row)',cursor:onSelectTrade?'pointer':'default'}}>{columns.map(col => {const value=trade[col.key]; const pnl=col.key === 'pnl_net' || col.key === 'pnl_pct'; return <div role="cell" key={col.key} style={{padding:'4px 6px',textAlign:col.numeric?'right':'left',whiteSpace:'nowrap',overflow:'hidden',textOverflow:'ellipsis',color:pnl && value > 0 ? 'var(--color-positive)' : 'var(--color-text)',boxShadow:pnl && value < 0 ? 'inset 3px 0 var(--color-negative)' : undefined,background:pnl && value < 0 ? 'var(--color-surface-2)' : undefined}}>{cell(col.key,trade)}</div>})}</div> })}</div>
      {hasMore && <div ref={sentinelRef} style={{padding:8,color:'var(--color-text-secondary)'}}>{loading ? 'Cargando más trades...' : ''}</div>}
      {!hasMore && trades.length > 0 && <div style={{padding:8,color:'var(--color-text-secondary)'}}>{formatNumber(trades.length,0)} de {formatNumber(total,0)} trades</div>}
    </div>
  </div>
}

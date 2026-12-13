import { useState } from 'react'
import useStrategyTrades from '../../hooks/useStrategyTrades'
import HelpPopover from './HelpPopover'
import VirtualizedTradesTable from './VirtualizedTradesTable'
import TradeDetailDrawer from './TradeDetailDrawer'
import { formatNumber, formatPnl, formatDuration } from '../../utils/formatNumber'

const control = { height: 28, padding: '0 8px', border: '1px solid var(--color-border)', borderRadius: 6, background: 'var(--color-panel-alt)', color: 'var(--color-text)', fontSize: 11, cursor: 'pointer' }

export default function StrategyTradesPanel({ strategyId, strategyName, onClose, onSelectTrade }: { strategyId: any; strategyName?: any; onClose?: any; onSelectTrade?: any }) {
  const [selectedTrade, setSelectedTrade] = useState<any>(null)
  const { trades, total, stats, loading, error, hasMore, filters, setFilters, sort, setSort, loadMore, reload } = useStrategyTrades(strategyId, { pageSize: 100 })
  const counts = trades.reduce((acc: Record<string, number>, trade: any) => {
    if (typeof trade.exit_reason === 'string' && trade.exit_reason.trim()) acc[trade.exit_reason] = (acc[trade.exit_reason] || 0) + 1
    return acc
  }, {})
  const reasons = Object.entries(counts) as [string, number][]
  const counted = reasons.reduce((sum, [, count]) => sum + count, 0)
  const colors = ['var(--color-negative)', 'var(--color-positive)', 'var(--color-focus-ring)', 'var(--color-warning)', 'var(--color-text-muted)']
  const cards = stats && [
    ['WIN RATE', stats.win_rate == null ? 'Sin datos · requiere backend' : `${formatNumber(stats.win_rate, 1)}%`, `${stats.wins ?? '—'}W / ${stats.losses ?? '—'}L / ${stats.breakevens ?? '—'}BE`],
    ['TOTAL PnL', formatPnl(stats.total_pnl_net)], ['AVG PnL', formatPnl(stats.avg_pnl_net)],
    ['MEJOR', formatPnl(stats.best_trade_pnl)], ['PEOR', formatPnl(stats.worst_trade_pnl)],
    ['TRADES', formatNumber(stats.total_trades, 0), `Dur. media: ${formatDuration(stats.avg_duration_seconds)}`],
  ]
  return <div className="gen-trades-detail" style={{ background: 'var(--color-panel)', border: '1px solid var(--color-border-row)', borderRadius: 10, padding: 12, color: 'var(--color-text)', fontSize: 11, minWidth: 0 }}>
    <style>{`.gen-trades-detail button:focus-visible,.gen-trades-detail select:focus-visible,.gen-trades-detail [tabindex]:focus-visible,.trade-drawer button:focus-visible {outline:2px solid var(--color-focus-ring);outline-offset:2px}`}</style>
    <header style={{display:'flex', alignItems:'center', justifyContent:'space-between', gap:8, flexWrap:'wrap'}}>
      <strong style={{fontSize:13}}>Operaciones cerradas {strategyName && <span style={{color:'var(--color-text-secondary)', fontWeight:400}}>— {strategyName}</span>}</strong>
      <div style={{display:'flex', gap:6}}><button type="button" style={control} onClick={reload}>↺ Recargar</button>{onClose && <button type="button" style={control} onClick={onClose}>✕ Cerrar</button>}</div>
    </header>
    {cards ? <div style={{marginTop:8}}><div style={{color:'var(--color-text-secondary)'}}><span>Estadísticas globales · no reflejan filtro activo</span><HelpPopover label="Ayuda: Estadísticas globales">Estadísticas globales de la estrategia — no reflejan el filtro activo</HelpPopover></div><div style={{display:'flex', flexWrap:'wrap', gap:6, marginTop:4}}>{cards.map(([label, value, hint]) => <div key={label} style={{background:'var(--color-panel-alt)', border:'1px solid var(--color-border-row)', borderRadius:6, padding:'5px 8px', flex:'1 1 105px'}}><div style={{color:'var(--color-text-secondary)'}}>{label}</div><strong>{value}</strong>{hint && <div style={{color:'var(--color-text-secondary)'}}>{hint}</div>}</div>)}</div></div> : <div style={{color:'var(--color-text-secondary)', marginTop:8}}>{loading ? 'Cargando estadísticas...' : 'Sin datos · requiere backend'}</div>}
    <div style={{display:'flex', flexWrap:'wrap', alignItems:'center', gap:4, padding:'8px 0'}}>
      <div role="group" aria-label="PnL" style={{display:'flex', gap:4}}>{[['', 'Todas'], ['win', 'Ganadoras'], ['loss', 'Perdedoras'], ['breakeven', 'Breakeven']].map(([value,label]) => <button key={label} type="button" aria-pressed={filters.pnl_filter === value} onClick={() => setFilters({pnl_filter:value})} style={{...control, borderColor:filters.pnl_filter === value ? 'var(--color-focus-ring)' : 'var(--color-border)', background:filters.pnl_filter === value ? 'var(--color-surface-3)' : 'var(--color-panel-alt)'}}>{label}</button>)}</div>
      <select aria-label="Dirección" style={control} value={filters.direction} onChange={e => setFilters({direction:e.target.value})}><option value="">Todas las dir.</option><option>LONG</option><option>SHORT</option></select>
      <select aria-label="Modo de mercado" style={control} value={filters.market_mode} onChange={e => setFilters({market_mode:e.target.value})}><option value="">Todos los modos</option>{Object.keys(stats?.by_market_mode || {}).map(m => <option key={m}>{m}</option>)}</select>
      <select aria-label="Razón de salida" style={control} value={filters.exit_reason} onChange={e => setFilters({exit_reason:e.target.value})}><option value="">Todas las salidas</option>{Object.keys(stats?.exit_reasons || {}).map(r => <option key={r}>{r}</option>)}</select>
      <select aria-label="Parciales" style={control} value={String(filters.is_partial)} onChange={e => setFilters({is_partial:e.target.value})}><option value="">Completos + parciales</option><option value="false">Solo completos</option><option value="true">Solo parciales</option></select>
      <button type="button" style={control} onClick={() => setFilters({pnl_filter:'', exit_reason:'', direction:'', market_mode:'', is_partial:''})}>Limpiar filtros</button><span style={{color:'var(--color-text-secondary)'}}>{formatNumber(total, 0)} trades</span>
    </div>
    {reasons.length > 0 && <div style={{display:'flex', flexWrap:'wrap', gap:8, alignItems:'center', borderTop:'1px solid var(--color-border-row)', padding:'8px 0'}}><strong>Motivos de salida</strong><div aria-hidden="true" style={{display:'flex', width:180, height:7}}>{reasons.map(([reason,count], i) => <span key={reason} style={{width:`${count / counted * 100}%`, background:colors[i % colors.length]}} />)}</div>{reasons.map(([reason,count]) => <span key={reason}>{reason} {formatNumber(count, 0)}</span>)}<span style={{color:'var(--color-text-secondary)'}}>operaciones cargadas · filtro activo ({counted} con motivo)</span></div>}
    {error && <div role="alert" style={{color:'var(--color-text)', borderLeft:'3px solid var(--color-negative)', background:'var(--color-surface-2)', padding:8}}>{error}</div>}
    {loading && trades.length === 0 && <div>Cargando trades...</div>}
    {(!loading || trades.length > 0) && !error && <VirtualizedTradesTable trades={trades} total={total} loading={loading} hasMore={hasMore} sort={sort} setSort={setSort} loadMore={loadMore} onSelectTrade={(trade: any) => { setSelectedTrade(trade); onSelectTrade?.(trade) }} />}
    <TradeDetailDrawer trade={selectedTrade} strategyId={strategyId} onClose={() => setSelectedTrade(null)} />
  </div>
}

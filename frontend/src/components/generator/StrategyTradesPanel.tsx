/**
 * StrategyTradesPanel — Panel de operaciones cerradas por estrategia.
 *
 * Props:
 *   strategyId    — number  (requerido)
 *   strategyName  — string  (opcional, para el header)
 *   onClose       — () => void  (opcional)
 *   onSelectTrade — (trade) => void  (opcional)
 */

import useStrategyTrades from '../../hooks/useStrategyTrades'
import VirtualizedTradesTable from './VirtualizedTradesTable'
import TradeDetailDrawer from './TradeDetailDrawer'
import { useState } from 'react'
import { formatPnl, formatDuration } from '../../utils/formatNumber'
import { formatNumber } from '../../utils/formatNumber'

// ── Colores semánticos ────────────────────────────────────────────────────────

const pnlColor = (v: any) => v == null ? '#94a3b8' : v > 0 ? '#22c55e' : v < 0 ? '#ef4444' : '#94a3b8'
const wrColor  = (v: any) => v >= 55 ? '#22c55e' : v >= 45 ? '#f59e0b' : '#ef4444'
// Generator --muted. #6b7280/#4b5563 fail 4.5:1 on navy #0B1026 and deep #121A3A.
const CHROME = '#A7B3D0'
// ── StatsBar ──────────────────────────────────────────────────────────────────

function StatCard({ label, value, color, hint }: { label?: any; value?: any; color?: any; hint?: any }) {
  return (
    <div className="bg-panel-alt border border-border" style={{
      borderRadius: 4,
      padding: '4px 6px',
      minWidth: 72,
      flex: '1 1 72px',
    }}>
      <div style={{ color: CHROME, fontSize: 10, marginBottom: 0 }}>{label}</div>
      <div style={{ color: color || '#e5e7eb', fontFamily: 'monospace', fontSize: 14, fontWeight: 'bold' }}>
        {value}
      </div>
      {hint && <div style={{ color: CHROME, fontSize: 9, marginTop: 1 }}>{hint}</div>}
    </div>
  )
}

function finiteCount(value: unknown): number {
  const count = Number(value)
  return Number.isFinite(count) ? count : 0
}

/** Stats globales vacías y lista sin filas: no hay desglose histórico, no un cero real. */
function isMissingBreakdown(stats: any, trades: any[], total: unknown): boolean {
  if (!stats) return false
  return finiteCount(stats.total_trades) === 0 && trades.length === 0 && finiteCount(total) === 0
}

function StatsBar({ stats, missing }: { stats?: any; missing?: boolean }) {
  if (!stats) {
    return (
      <div style={{ color: CHROME, fontFamily: 'monospace', fontSize: 11, padding: '2px 0' }}>
        Cargando estadísticas...
      </div>
    )
  }

  if (missing) {
    return (
      <div role="status" aria-label="Sin desglose" style={{ color: '#e5e7eb', fontFamily: 'monospace', fontSize: 12, padding: '2px 0' }}>
        Sin desglose
      </div>
    )
  }

  const wr = stats.win_rate ?? 0

  return (
    <div>
      {/* Nota: estadísticas GLOBALES de la estrategia, no del filtro activo */}
      <div style={{ color: CHROME, fontSize: 10, marginBottom: 2, fontFamily: 'monospace' }}>
        ℹ️ Estadísticas globales de la estrategia — no reflejan el filtro activo
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
        <StatCard
          label="WIN RATE"
          value={`${formatNumber(wr, 1)}%`}
          color={wrColor(wr)}
          hint={`${stats.wins}W / ${stats.losses}L / ${stats.breakevens}BE`}
        />
        <StatCard
          label="TOTAL PnL"
          value={formatPnl(stats.total_pnl_net)}
          color={pnlColor(stats.total_pnl_net)}
        />
        <StatCard
          label="AVG PnL"
          value={formatPnl(stats.avg_pnl_net)}
          color={pnlColor(stats.avg_pnl_net)}
        />
        <StatCard
          label="MEJOR"
          value={formatPnl(stats.best_trade_pnl)}
          color="#22c55e"
        />
        <StatCard
          label="PEOR"
          value={formatPnl(stats.worst_trade_pnl)}
          color="#ef4444"
        />
        <StatCard
          label="TRADES"
          value={formatNumber(stats.total_trades, 0)}
          color="#e5e7eb"
          hint={`Dur. media: ${formatDuration(stats.avg_duration_seconds)}`}
        />
      </div>
    </div>
  )
}

// ── FilterBar ─────────────────────────────────────────────────────────────────

const selectStyle: Record<string, any> = {
  background: '#0d1117',
  border: '1px solid #1e293b',
  borderRadius: 4,
  color: '#e5e7eb',
  fontFamily: 'monospace',
  fontSize: 11,
  padding: '3px 6px',
  cursor: 'pointer',
}

function FilterBar({ filters, setFilters, total, stats, missing }: { filters: any; setFilters: any; total?: any; stats?: any; missing?: boolean }) {
  const exitReasons = Object.keys(stats?.exit_reasons || {})
  const marketModes = Object.keys(stats?.by_market_mode || {})
  const resultButtons = [
    ['', 'All'],
    ['win', 'Wins'],
    ['loss', 'Losses'],
    ['breakeven', 'Breakeven'],
  ]

  return (
    <div style={{
      display: 'flex',
      flexWrap: 'wrap',
      gap: 4,
      alignItems: 'center',
      padding: '2px 0',
    }}>
      {/* PnL filter */}
      <div style={{ display: 'flex', gap: 4 }}>
        {resultButtons.map(([value, label]) => {
          const active = filters.pnl_filter === value
          return (
            <button
              key={value || 'all'}
              type="button"
              onClick={() => setFilters({ pnl_filter: value })}
              style={{
                ...selectStyle,
                color: active ? '#e5e7eb' : '#94a3b8',
                borderColor: active ? '#3b82f6' : '#1e293b',
                background: active ? '#1e3a5f' : '#0d1117',
              }}
            >
              {label}
            </button>
          )
        })}
      </div>

      {/* Dirección */}
      <select
        aria-label="Dirección"
        style={selectStyle}
        value={filters.direction}
        onChange={(e) => setFilters({ direction: e.target.value })}
      >
        <option value="">Todas las dir.</option>
        <option value="LONG">LONG</option>
        <option value="SHORT">SHORT</option>
      </select>

      {/* Market mode */}
      <select
        aria-label="Modo de mercado"
        style={selectStyle}
        value={filters.market_mode}
        onChange={(e) => setFilters({ market_mode: e.target.value })}
      >
        <option value="">Todos los modos</option>
        {marketModes.map((m) => <option key={m} value={m}>{m}</option>)}
      </select>

      {/* Exit reason */}
      <select
        aria-label="Razón de salida"
        style={selectStyle}
        value={filters.exit_reason}
        onChange={(e) => setFilters({ exit_reason: e.target.value })}
      >
        <option value="">Todas las salidas</option>
        {exitReasons.map((r) => <option key={r} value={r}>{r}</option>)}
      </select>

      {/* Parciales */}
      <select
        aria-label="Parciales"
        style={selectStyle}
        value={filters.is_partial}
        onChange={(e) => setFilters({ is_partial: e.target.value })}
      >
        <option value="">Completos + parciales</option>
        <option value="false">Solo completos</option>
        <option value="true">Solo parciales</option>
      </select>

      {!missing && (
        <span style={{ color: CHROME, fontFamily: 'monospace', fontSize: 11, marginLeft: 'auto' }}>
          {formatNumber(total, 0)} trades
        </span>
      )}

      <button
        type="button"
        style={{ ...selectStyle, color: '#93c5fd' }}
        onClick={() => setFilters({ pnl_filter: '', exit_reason: '', direction: '', market_mode: '', is_partial: '' })}
      >
        Limpiar filtros
      </button>
    </div>
  )
}

// ── StrategyTradesPanel ───────────────────────────────────────────────────────

interface StrategyTradesPanelProps {
  strategyId: any
  strategyName?: any
  onClose?: any
  onSelectTrade?: any
}

export default function StrategyTradesPanel({
  strategyId,
  strategyName,
  onClose,
  onSelectTrade,
}: StrategyTradesPanelProps) {
  const [selectedTrade, setSelectedTrade] = useState<any>(null)
  const {
    trades,
    total,
    stats,
    loading,
    error,
    hasMore,
    filters,
    setFilters,
    sort,
    setSort,
    loadMore,
    reload,
  } = useStrategyTrades(strategyId, { pageSize: 100 })
  const missingBreakdown = isMissingBreakdown(stats, trades, total)

  return (
    <div className="bg-panel border border-border gen-trades-detail" style={{
      borderRadius: 8,
      padding: '8px 10px',
      fontFamily: 'monospace',
      fontSize: 12,
      color: '#e5e7eb',
      display: 'flex',
      flexDirection: 'column',
      gap: 4,
    }}>
      <style>{".gen-trades-detail :is(button,select):focus-visible{outline:2px solid #C4B5FD;outline-offset:1px}"}</style>
      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <div>
          <span style={{ fontWeight: 'bold', color: '#f9fafb', fontSize: 13 }}>
            Operaciones cerradas
          </span>
          {strategyName && (
            <span style={{ color: CHROME, marginLeft: 8, fontSize: 11 }}>
              — {strategyName}
            </span>
          )}
        </div>
        <div style={{ display: 'flex', gap: 4 }}>
          <button
            style={{
              background: 'transparent',
              border: '1px solid #374151',
              borderRadius: 4,
              color: '#93c5fd',
              fontFamily: 'monospace',
              fontSize: 11,
              padding: '2px 8px',
              cursor: 'pointer',
            }}
            onClick={reload}
          >
            ↺ Recargar
          </button>
          {onClose && (
            <button
              style={{
                background: 'transparent',
                border: '1px solid #374151',
                borderRadius: 4,
                color: CHROME,
                fontFamily: 'monospace',
                fontSize: 11,
                padding: '2px 8px',
                cursor: 'pointer',
              }}
              onClick={onClose}
            >
              ✕ Cerrar
            </button>
          )}
        </div>
      </div>

      {/* Stats */}
      <StatsBar stats={stats} missing={missingBreakdown} />

      {/* Filtros */}
      <FilterBar
        filters={filters}
        setFilters={setFilters}
        total={total}
        stats={stats}
        missing={missingBreakdown}
      />

      {/* Error */}
      {error && (
        <div style={{
          background: '#450a0a',
          border: '1px solid #ef4444',
          borderRadius: 4,
          padding: '4px 8px',
          color: '#fca5a5',
          fontSize: 11,
        }}>
          {error}
        </div>
      )}

      {/* Loading inicial */}
      {loading && trades.length === 0 && (
        <div style={{ color: CHROME, textAlign: 'center', padding: '8px 0' }}>
          Cargando trades...
        </div>
      )}

      {/* Tabla */}
      {(!loading || trades.length > 0) && !error && !missingBreakdown && (
        <VirtualizedTradesTable
          trades={trades}
          total={total}
          loading={loading}
          hasMore={hasMore}
          sort={sort}
          setSort={setSort}
          loadMore={loadMore}
          onSelectTrade={(trade) => {
            setSelectedTrade(trade)
            onSelectTrade?.(trade)
          }}
        />
      )}

      <TradeDetailDrawer
        trade={selectedTrade}
        strategyId={strategyId}
        onClose={() => setSelectedTrade(null)}
      />
    </div>
  )
}

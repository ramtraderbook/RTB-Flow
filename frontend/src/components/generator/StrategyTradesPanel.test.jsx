import React from 'react'
import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import StrategyTradesPanel from './StrategyTradesPanel'

const state = vi.hoisted(() => ({ setFilters: vi.fn(), reload: vi.fn() }))
vi.mock('../../hooks/useStrategyTrades', () => ({ default: () => ({ trades: [
  { id: 1, trade_idx: 1, exit_reason: 'stop_loss' },
  { id: 2, trade_idx: 2, exit_reason: 'stop_loss' },
  { id: 3, trade_idx: 3, exit_reason: 'take_profit_1' },
], total: 3, stats: { exit_reasons: {}, by_market_mode: {} }, loading: false, error: null, hasMore: false, filters: { pnl_filter: '', direction: '', market_mode: '', exit_reason: '', is_partial: '' }, setFilters: state.setFilters, sort: {field: 'trade_idx', order: 'asc'}, setSort: vi.fn(), loadMore: vi.fn(), reload: state.reload }) }))
vi.mock('./VirtualizedTradesTable', () => ({ default: () => <div>Tabla</div> }))
vi.mock('./TradeDetailDrawer', () => ({ default: () => null }))

describe('StrategyTradesPanel', () => {
  it('sends each PnL chip and clears the existing filters', () => {
    render(<StrategyTradesPanel strategyId={1} />)
    for (const [label, value] of [['Todas', ''], ['Ganadoras', 'win'], ['Perdedoras', 'loss'], ['Breakeven', 'breakeven']]) {
      fireEvent.click(screen.getByRole('button', { name: label }))
      expect(state.setFilters).toHaveBeenLastCalledWith({ pnl_filter: value })
    }
    fireEvent.click(screen.getByRole('button', { name: 'Limpiar filtros' }))
    expect(state.setFilters).toHaveBeenLastCalledWith({ pnl_filter: '', exit_reason: '', direction: '', market_mode: '', is_partial: '' })
    fireEvent.click(screen.getByRole('button', { name: /Recargar/ }))
    expect(state.reload).toHaveBeenCalled()
  })
  it('explica el alcance de las estadísticas globales', () => {
    render(<StrategyTradesPanel strategyId={1} />)
    const full = 'Estadísticas globales de la estrategia — no reflejan el filtro activo'
    expect(screen.queryByText(full)).not.toBeInTheDocument()
    expect(screen.getByText('Estadísticas globales · no reflejan filtro activo')).toBeVisible()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Estadísticas globales' }))
    expect(screen.getByRole('tooltip')).toHaveTextContent(full)
  })
  it('shows counts based on loaded trades, not global stats', () => {
    render(<StrategyTradesPanel strategyId={1} />)
    expect(screen.getByText('stop_loss 2')).toBeTruthy()
    expect(screen.getByText('take_profit_1 1')).toBeTruthy()
    expect(screen.getByText(/operaciones cargadas/)).toBeTruthy()
  })
})

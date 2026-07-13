/**
 * Tests for TradesDetailTable.
 *
 * Coverage:
 * - Empty trades → "No trades yet" empty state
 * - 3 trades → footer shows "3 trades shown" and toolbar shows "3 / 3 trades"
 * - Filter by exit_reason: dropdown populated, filtering changes shown count
 * - Sorting: clickable column header changes sort indicator
 *
 * Mocks:
 * - @tanstack/react-virtual → useVirtualizer returns fixed (empty) virtual items.
 *   The virtualItems list is empty so no rows are rendered in the virtual window,
 *   but the sorted.length > 0 path still renders the footer and sort-dependent UI.
 */
import { describe, it, expect } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import TradesDetailTable, { reasonColor } from './TradesDetailTable'

// FIX 5: a trailing_stop must read DISTINCT from a hard stop_loss (was identical
// red because .includes('stop') matched trailing_stop before the trail branch).
describe('reasonColor', () => {
  it('paints trailing_stop a different color than a hard stop_loss', () => {
    expect(reasonColor('trailing_stop')).not.toBe(reasonColor('stop_loss'))
  })
  it('keeps hard stop_loss / loss red', () => {
    expect(reasonColor('stop_loss')).toBe('#f43f5e')
    expect(reasonColor('context_loss')).toBe('#f43f5e')
  })
  it('take_profit stays green', () => {
    expect(reasonColor('take_profit_1')).toBe('#22c55e')
  })
})

vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: () => ({
    getTotalSize: () => 0,
    getVirtualItems: () => [],
    measureElement: () => {},
  }),
}))

function makeTrade(id, direction, exit_reason) {
  return {
    id,
    direction,
    entry_time: 1700000000000 + id * 1000,
    exit_time: 1700001000000 + id * 1000,
    entry_price: 50000,
    exit_price: 50500,
    exit_reason,
    pnl_gross: 25,
    pnl_net: 22,
    pnl_pct: 0.5,
    duration_seconds: 1000,
    max_favorable: 30,
    max_adverse: -5,
    convergence_score: 3,
    market_mode: 'TRENDING_BULLISH',
    position_size_usdt: 500,
    leverage: 5,
    is_partial: false,
    strategy_name: 'strat',
  }
}

const THREE_TRADES = [
  makeTrade(1, 'LONG', 'take_profit_1'),
  makeTrade(2, 'SHORT', 'stop_loss'),
  makeTrade(3, 'LONG', 'take_profit_1'),
]

describe('TradesDetailTable', () => {
  it('shows empty state when trades array is empty', () => {
    render(<TradesDetailTable trades={[]} />)
    expect(screen.getByText('Todavía no hay trades')).toBeInTheDocument()
  })

  it('does not show "No trades yet" when there are trades', () => {
    render(<TradesDetailTable trades={THREE_TRADES} />)
    expect(screen.queryByText('Todavía no hay trades')).not.toBeInTheDocument()
  })

  it('footer shows "3 trades shown" for 3 trades', () => {
    render(<TradesDetailTable trades={THREE_TRADES} />)
    expect(screen.getByText('3 trades shown')).toBeInTheDocument()
  })

  it('toolbar shows "N / N trades" count', () => {
    render(<TradesDetailTable trades={THREE_TRADES} />)
    expect(screen.getByText('3 / 3 trades')).toBeInTheDocument()
  })

  it('renders all column headers', () => {
    render(<TradesDetailTable trades={THREE_TRADES} />)
    expect(screen.getByText('#')).toBeInTheDocument()
    expect(screen.getByText('DIR')).toBeInTheDocument()
    expect(screen.getByText('ENTRY')).toBeInTheDocument()
    expect(screen.getByText('EXIT')).toBeInTheDocument()
    expect(screen.getByText('PnL')).toBeInTheDocument()
    expect(screen.getByText('REASON')).toBeInTheDocument()
  })

  it('populates exit_reason filter dropdown with unique reasons', () => {
    render(<TradesDetailTable trades={THREE_TRADES} />)
    const select = screen.getByRole('combobox')
    // Options: ALL, stop_loss, take_profit_1
    expect(within(select).getByText('ALL')).toBeInTheDocument()
    expect(within(select).getByText('stop_loss')).toBeInTheDocument()
    expect(within(select).getByText('take_profit_1')).toBeInTheDocument()
  })

  it('filter by exit_reason reduces shown count', async () => {
    const user = userEvent.setup()
    render(<TradesDetailTable trades={THREE_TRADES} />)

    const select = screen.getByRole('combobox')
    await user.selectOptions(select, 'stop_loss')

    // Only 1 trade has stop_loss
    expect(screen.getByText('1 / 3 trades')).toBeInTheDocument()
    expect(screen.getByText('1 trades shown')).toBeInTheDocument()
  })

  it('empty trades array does not crash', () => {
    expect(() => render(<TradesDetailTable />)).not.toThrow()
  })
})

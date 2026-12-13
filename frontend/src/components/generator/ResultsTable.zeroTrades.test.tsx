import { it, expect, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import ResultsTable from './ResultsTable'
import { useGeneratorStore } from '../../hooks/useGenerator'

vi.mock('../../hooks/useGenerator', () => ({ useGeneratorStore: vi.fn() }))

it.each(['SCREENING', 'VALIDATED'].flatMap(result_class => [0, null].map(total_trades => ({ result_class, total_trades }))))('shows undefined metrics for $result_class with $total_trades trades without hiding fitness', ({ result_class, total_trades }) => {
  const row = { id: 1, strategy_name: 'Zero', result_class, total_trades, profit_factor: 0, win_rate: 0, max_drawdown_pct: 0, ret_dd_ratio: 0, stagnation_pct: 100, fitness_score: 0 }
  vi.mocked(useGeneratorStore).mockReturnValue({ results: [row], allResults: [row], status: 'completed', sortKey: 'fitness_score', sortDir: 'desc', runType: 'auto', setExpanded: vi.fn() } as any)
  render(<ResultsTable />)
  const cells = within(screen.getByText('Zero').closest('tr')!).getAllByRole('cell')
  const start = result_class === 'SCREENING' ? 3 : 11
  for (const index of [start, start + 1, start + 2, start + 4, start + 5]) {
    expect(cells[index]).toHaveTextContent('—')
    expect(cells[index]).toHaveAttribute('title', 'sin trades')
  }
  expect(cells[start + 3]).toHaveTextContent(total_trades === 0 ? /^0$/ : /^—$/)
  expect(cells[start + 6]).toHaveTextContent('0,000')
  expect(screen.getByText('Zero').closest('td')).toHaveClass('gen-results-sticky-identity')
  expect(screen.getByRole('button', { name: 'View' }).closest('td')).toHaveClass('gen-results-sticky-actions')
})

it('retains real zero metrics when trades exist and renders null fitness as undefined', () => {
  const row = { id: 2, strategy_name: 'Real', result_class: 'SCREENING', total_trades: 1, profit_factor: 0, win_rate: 0, max_drawdown_pct: 0, ret_dd_ratio: 0, stagnation_pct: 0, fitness_score: null }
  vi.mocked(useGeneratorStore).mockReturnValue({ results: [row], allResults: [row], status: 'completed', sortKey: 'fitness_score', sortDir: 'desc', runType: 'auto', setExpanded: vi.fn() } as any)
  render(<ResultsTable />)
  const cells = within(screen.getByText('Real').closest('tr')!).getAllByRole('cell')
  for (const [index, value] of [[3, '0,00'], [4, '0,0%'], [5, '0,0%'], [7, '0,00'], [8, '0,0%']] as const) expect(cells[index]).toHaveTextContent(value)
  expect(cells[9]).toHaveTextContent('—')
})

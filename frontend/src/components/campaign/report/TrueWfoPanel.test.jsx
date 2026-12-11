import { it, expect } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import TrueWfoPanel from './TrueWfoPanel'

it('shows only projected fold evidence, partial stop, trial counts and DSR', () => {
  render(<TrueWfoPanel data={{ verdict: 'INCONCLUSIVE', partial: true, stopped_at: { fold: 1, stage: 'legacy_train' }, reason: 'dispatch failed', selection_trials: 15, dsr: { n_trials: 15, n_returns: 2, dsr: 0.1234 }, folds: [{ train_window: ['2020-01-01','2020-01-10'], forward_window: ['2020-01-11','2020-01-15'], selected_point_id: 'p0001', train_objective: 1.5, forward: { native: { pnl: 1234.5, pnl_pct: 2.5, decay: -0.5 }, legacy: { pnl: 100, pnl_pct: 1, decay: -0.8 } } }] }} searchCost={{ validation_runs: 8 }} />)
  const table = within(screen.getByRole('table'))
  for (const value of ['2020-01-01', '2020-01-15', 'p0001', '1.234,50', '100,00']) expect(table.getByText(value, { exact: false })).toBeInTheDocument()
  expect(screen.getByText(/legacy_train/)).toBeInTheDocument()
  expect(screen.getByText(/dispatch failed/)).toBeInTheDocument()
  expect(screen.getByText(/0,1234/)).toBeInTheDocument()
  expect(screen.queryByText(/veredicto de fold/i)).not.toBeInTheDocument()
})
it('distinguishes no true WFO evidence from errors', () => {
  const { rerender } = render(<TrueWfoPanel />)
  expect(screen.getByText(/no true WFO evidence/i)).toBeInTheDocument()
  rerender(<TrueWfoPanel error />)
  expect(screen.getByText(/error al cargar/i)).toBeInTheDocument()
})

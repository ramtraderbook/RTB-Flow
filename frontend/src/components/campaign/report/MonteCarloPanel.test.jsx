import { it, expect } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import MonteCarloPanel from './MonteCarloPanel'

it('shows per-model verified percentiles, configuration and funding status without inference', () => {
  render(<MonteCarloPanel data={{ method: 'moving_block', n_sims: 1000, block_length: 5, dropout: 0.1, models: {
    native: { verdict: 'PASS', funding_stress: 'applied', stats: { profit: { p10: 1234.5, p50: 1500, p90: 2000 }, drawdown_pct: { p90: 12.5 } }, iid_comparison: { method: 'iid', diagnostic_only: true } },
    legacy: { verdict: 'INCONCLUSIVE', funding_stress: 'not_applied (no verified exposure)', stats: { reason: 'funding cash flow does not match accrued funding' } },
  } }} />)
  const native = within(screen.getByRole('region', { name: 'native' }))
  expect(native.getByText('1.234,50')).toHaveStyle({ textAlign: 'right' })
  expect(native.getByText('12,50')).toBeInTheDocument()
  expect(native.getByText('applied')).toBeInTheDocument()
  const legacy = within(screen.getByRole('region', { name: 'legacy' }))
  expect(legacy.getByText(/not_applied \(no verified exposure\)/)).toBeInTheDocument()
  expect(legacy.getByText(/funding cash flow does not match/)).toBeInTheDocument()
  expect(screen.getByText('moving_block')).toBeInTheDocument()
  expect(screen.getByText('iid')).toBeInTheDocument()
})

it('distinguishes missing data and request error', () => {
  const { rerender } = render(<MonteCarloPanel />)
  expect(screen.getByText(/sin evidencia monte carlo/i)).toBeInTheDocument()
  rerender(<MonteCarloPanel error />)
  expect(screen.getByText(/error al cargar/i)).toBeInTheDocument()
})

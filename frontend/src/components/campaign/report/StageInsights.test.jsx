import { it, expect } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import StageInsights from './StageInsights'

it('presents OAT and stress quantiles in European format', () => {
  render(<StageInsights sensitivity={{ present: true, details: { oat: { points: [{ parameter: 'sl', value: 2, trades: 3, pnl: 1234.56, robust: true }] } }, mc_stress: { n_sims: 1000, final_profit_p10: -10, final_profit_p50: 2345.67, final_profit_p90: 99, drawdown_p50: 2, drawdown_p95: 8, risk_of_ruin: .1 } }} />)
  expect(screen.getByText('2.345,67')).toBeInTheDocument()
  expect(within(screen.getByRole('table', { name: 'Puntos OAT' })).getByText('Robusto')).toBeInTheDocument()
  expect(screen.getByText('10,00%')).toBeInTheDocument()
})
it('states absent sensitivity explicitly', () => {
  render(<StageInsights />)
  expect(within(screen.getByLabelText('Sensibilidad')).getAllByText('No disponible').length).toBeGreaterThan(0)
})

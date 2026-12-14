import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import MinNotionalWarning from './MinNotionalWarning'

it('warns for fixed sizing clamped by capital', () => {
  render(<MinNotionalWarning config={{ initial_capital: 40, leverage: 2, combinator: { sizing_mode: 'fixed_usd', fixed_usd_amount: 60 } }} />)
  expect(screen.getByText(/Orden base 80 USDT < mínimo 100 USDT/)).toBeTruthy()
})

it('warns when convergence base exceeds the simulator position cap', () => {
  render(<MinNotionalWarning config={{ initial_capital: 60, leverage: 1, combinator: { sizing_mode: 'convergence', base_pct: 150 } }} />)
  expect(screen.getByText(/Orden base 60 USDT < mínimo 100 USDT/)).toBeTruthy()
})

import { describe, expect, it } from 'vitest'
import { baseNotional, MIN_NOTIONAL_USDT } from './minNotional'

const fixed = (capital: number, amount: number) => ({
  initial_capital: capital, leverage: 2,
  combinator: { sizing_mode: 'fixed_usd', fixed_usd_amount: amount },
})

describe('baseNotional', () => {
  it('clamps fixed margin to available capital', () => {
    expect(baseNotional(fixed(40, 60))).toBe(80)
  })

  it.each([
    [50, 60, 100, false], [49.995, 60, 99.99, true],
    [100, 50, 100, false], [100, 49.995, 99.99, true],
  ])('handles the minimum boundary with capital %s and fixed amount %s', (capital, amount, expected, rejected) => {
    const notional = baseNotional(fixed(capital, amount))!
    expect(notional).toBeCloseTo(expected, 8)
    expect(notional < MIN_NOTIONAL_USDT).toBe(rejected)
  })

  it('preserves convergence base sizing', () => {
    expect(baseNotional({ initial_capital: 1000, leverage: 2, combinator: { sizing_mode: 'convergence', base_pct: 5 } })).toBe(100)
  })
})

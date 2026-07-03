/**
 * Tests for BacktestPanel — NaN guard fix (FIX 3).
 *
 * Numeric inputs (Capital, Leverage, Slippage %, Monto fijo) use parseFloat/
 * parseInt; an empty field yields NaN. The submit button must be disabled
 * while any required numeric field is NaN, so an invalid value never reaches
 * the backend.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import BacktestPanel from './BacktestPanel'

beforeEach(() => {
  global.fetch = vi.fn(() =>
    Promise.resolve({ ok: true, json: async () => ({}) }),
  )
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('BacktestPanel — NaN guard (FIX 3)', () => {
  it('disables "Iniciar Backtest" when Capital is cleared (NaN)', async () => {
    render(<BacktestPanel />)

    const capitalInput = screen.getByDisplayValue('500')
    fireEvent.change(capitalInput, { target: { value: '' } })

    const btn = screen.getByText('▶ Iniciar Backtest')
    expect(btn).toBeDisabled()
  })

  it('re-enables the button once a valid numeric value is entered again', async () => {
    render(<BacktestPanel />)

    const capitalInput = screen.getByDisplayValue('500')
    fireEvent.change(capitalInput, { target: { value: '' } })
    expect(screen.getByText('▶ Iniciar Backtest')).toBeDisabled()

    fireEvent.change(capitalInput, { target: { value: '750' } })
    expect(screen.getByText('▶ Iniciar Backtest')).not.toBeDisabled()
  })

  it('disables the button when Leverage is cleared (NaN)', async () => {
    render(<BacktestPanel />)

    const leverageInput = screen.getByDisplayValue('5')
    fireEvent.change(leverageInput, { target: { value: '' } })

    expect(screen.getByText('▶ Iniciar Backtest')).toBeDisabled()
  })
})

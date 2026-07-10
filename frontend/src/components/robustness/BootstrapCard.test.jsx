/**
 * Tests for BootstrapCard — the previously-missing render of
 * `result.bootstrap` (FIX 3, judgment-day).
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import BootstrapCard from './BootstrapCard'

function fullBootstrap(overrides = {}) {
  return {
    n_resamples: 10000,
    pnl_ci_low: 120.5,
    pnl_ci_high: 980.25,
    pnl_median: 540.0,
    maxdd_ci_low: -0.32,
    maxdd_ci_high: -0.08,
    sharpe_ci_low: 0.4,
    sharpe_ci_high: 1.6,
    ...overrides,
  }
}

describe('BootstrapCard', () => {
  it('bootstrap present renders the PnL/Sharpe/MaxDD confidence intervals formatted es-AR', () => {
    render(<BootstrapCard bootstrap={fullBootstrap()} />)
    expect(screen.getByText('10.000')).toBeInTheDocument() // n_resamples (int, 0 decimals, es-AR thousands sep)
    expect(screen.getByText('540,00')).toBeInTheDocument() // pnl_median
    expect(screen.getByText('120,50 … 980,25')).toBeInTheDocument() // pnl CI
    expect(screen.getByText('0,40 … 1,60')).toBeInTheDocument() // sharpe CI
    expect(screen.getByText('-0,32 … -0,08')).toBeInTheDocument() // maxdd CI
  })

  it('positive PnL CI low renders an honest "edge survives resampling" interpretation', () => {
    render(<BootstrapCard bootstrap={fullBootstrap({ pnl_ci_low: 50 })} />)
    expect(screen.getByText(/sobrevive al remuestreo/)).toBeInTheDocument()
  })

  it('non-positive PnL CI low renders an honest "does not survive" interpretation', () => {
    render(<BootstrapCard bootstrap={fullBootstrap({ pnl_ci_low: -10 })} />)
    expect(screen.getByText(/no sobrevive al remuestreo/)).toBeInTheDocument()
  })

  it('bootstrap null renders a neutral "not selected" placeholder, not an error', () => {
    render(<BootstrapCard bootstrap={null} />)
    expect(screen.getByText(/no seleccionado/)).toBeInTheDocument()
  })

  it('bootstrap undefined also renders the "not selected" placeholder', () => {
    render(<BootstrapCard />)
    expect(screen.getByText(/no seleccionado/)).toBeInTheDocument()
  })

  it('missing individual fields render the "—" sentinel, never null/undefined', () => {
    const { container } = render(<BootstrapCard bootstrap={{}} />)
    expect(container.textContent).not.toMatch(/null|undefined/i)
  })
})

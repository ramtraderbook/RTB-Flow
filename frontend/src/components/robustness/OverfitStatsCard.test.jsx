import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import OverfitStatsCard from './OverfitStatsCard'

function fullStats(overrides = {}) {
  return {
    n_trials: 42,
    sharpe: 1.2345,
    skew: -0.5,
    kurtosis: 3.1,
    dsr: 0.72,
    psr_benchmark: 0.55,
    pbo: 0.31,
    pbo_status: 'computed',
    pbo_n_splits: 10,
    ...overrides,
  }
}

describe('OverfitStatsCard', () => {
  it('full populated overfit_stats renders all fields formatted es-AR', () => {
    render(<OverfitStatsCard overfitStats={fullStats()} />)
    expect(screen.getByText('42')).toBeInTheDocument()
    expect(screen.getByText('1,23')).toBeInTheDocument() // sharpe
    expect(screen.getByText('-0,50')).toBeInTheDocument() // skew
    expect(screen.getByText('3,10')).toBeInTheDocument() // kurtosis
    expect(screen.getByText('0,72')).toBeInTheDocument() // dsr
    expect(screen.getByText('10')).toBeInTheDocument() // pbo_n_splits
  })

  it('dsr null (n_trials<3) renders "not computable", no null/undefined leakage', () => {
    const { container } = render(
      <OverfitStatsCard overfitStats={fullStats({ dsr: null, n_trials: 2 })} />
    )
    expect(screen.getByText('not computable')).toBeInTheDocument()
    expect(container.textContent).not.toMatch(/null|undefined/i)
  })

  it('pbo_status insufficient_data renders "insufficient data", does not throw with pbo null', () => {
    render(
      <OverfitStatsCard
        overfitStats={fullStats({ pbo_status: 'insufficient_data', pbo: null })}
      />
    )
    expect(screen.getAllByText('insufficient data').length).toBeGreaterThan(0)
    expect(screen.getByText('not enough splits')).toBeInTheDocument()
  })

  it('dsr <= 0.6 (non-null) renders "weak after deflation"', () => {
    render(<OverfitStatsCard overfitStats={fullStats({ dsr: 0.4 })} />)
    expect(screen.getByText('weak after deflation')).toBeInTheDocument()
  })
})

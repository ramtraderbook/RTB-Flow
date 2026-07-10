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
    pbo_status: 'computed_single_config_proxy',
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

  it('dsr null (n_trades<3) renders "not computable", no null/undefined leakage', () => {
    const { container } = render(
      <OverfitStatsCard overfitStats={fullStats({ dsr: null, n_trials: 2 })} />
    )
    expect(screen.getByText('no calculable')).toBeInTheDocument()
    expect(container.textContent).not.toMatch(/null|undefined/i)
  })

  it('G8 — dsr interpretation copy says "n_trades < 3", not "n_trials < 3"', () => {
    // The backend guard (dsr.py) returns dsr=None on n_trades<3 (trade
    // count), NOT n_trials<3 (declared trials/configs) — the old copy
    // conflated the two, misleading a reader into thinking they need more
    // trials rather than more closed trades.
    render(<OverfitStatsCard overfitStats={fullStats({ dsr: null })} />)
    expect(screen.getByText(/n_trades < 3/)).toBeInTheDocument()
    expect(screen.queryByText(/n_trials < 3/)).not.toBeInTheDocument()
  })

  it('G8 round-2 fix — dsr=None copy is cause-agnostic, also covers the n_trials<2 aggregation guard', () => {
    // report.py's n_trials<2 aggregation guard (Fix 4) can ALSO produce
    // dsr=None, not just the per-fold n_trades<3 guard — a single-cause
    // message would misattribute the wrong guard. Assert the copy mentions
    // BOTH possible causes instead of asserting only one.
    render(<OverfitStatsCard overfitStats={fullStats({ dsr: null })} />)
    expect(screen.getByText(/n_trades < 3/)).toBeInTheDocument()
    expect(screen.getByText(/n_trials < 2/)).toBeInTheDocument()
  })

  it('pbo_status insufficient_data renders "insufficient data", does not throw with pbo null', () => {
    render(
      <OverfitStatsCard
        overfitStats={fullStats({ pbo_status: 'insufficient_data', pbo: null })}
      />
    )
    expect(screen.getAllByText('datos insuficientes').length).toBeGreaterThan(0)
    expect(screen.getByText('splits insuficientes')).toBeInTheDocument()
  })

  it('dsr <= 0.6 (non-null) renders "weak after deflation"', () => {
    render(<OverfitStatsCard overfitStats={fullStats({ dsr: 0.4 })} />)
    expect(screen.getByText('débil tras la deflación')).toBeInTheDocument()
  })

  it('G11 — pbo_status=computed_single_config_proxy is surfaced, distinct from a full multi-config PBO', () => {
    render(<OverfitStatsCard overfitStats={fullStats()} />)
    expect(screen.getByText(/configuración única/i)).toBeInTheDocument()
  })

  it('round-3 FIX B — legacy pbo_status=computed also renders the single-config proxy caveat', () => {
    // Legacy robustness.json artifacts (pre G11) can carry pbo_status:
    // 'computed' — the TS union was widened to tolerate it (Fix 5) but with
    // no runtime handling, silently dropping the disclaimer for those files.
    render(<OverfitStatsCard overfitStats={fullStats({ pbo_status: 'computed' })} />)
    expect(screen.getByText(/configuración única/i)).toBeInTheDocument()
  })
})

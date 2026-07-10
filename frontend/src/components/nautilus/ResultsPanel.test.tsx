/**
 * ResultsPanel tests — the trust-aware read-out of a completed backtest.
 *
 * The load-bearing behaviour: a SCREENING result must visibly refuse to be read
 * as PnL and must offer a one-click promotion; a VALIDATED result must not.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import ResultsPanel from './ResultsPanel'
import type { RunResult } from './nautilusApi'
import type { ResultClass } from './nautilusDoctrine'

function makeResult(resultClass: ResultClass): RunResult {
  return {
    run_id: 'r1',
    strategy: 'momentum_long',
    execution_mode: resultClass === 'SCREENING' ? 'compat_fixed_slippage' : 'nautilus_trade_fill',
    result_class: resultClass,
    trades: [],
    metrics: {
      initial_capital: 500,
      total_pnl: 123.45,
      total_pnl_pct: 24.69,
      win_rate: 55,
      profit_factor: 1.8,
      total_trades: 40,
      result_class: resultClass,
    },
  }
}

describe('ResultsPanel — SCREENING', () => {
  it('suppresses the PnL tiles and shows the promote CTA', () => {
    const onPromote = vi.fn()
    render(<ResultsPanel result={makeResult('SCREENING')} onPromote={onPromote} />)

    // The promote call-to-action is present.
    expect(
      screen.getByText(/Re-run with the Validación preset to find out\./),
    ).toBeInTheDocument()
    // PnL tiles are marked as not meaningful (degraded suppression).
    expect(screen.getAllByText('not meaningful').length).toBeGreaterThan(0)

    // The CTA button fires onPromote.
    fireEvent.click(screen.getByText('Apply Validación preset'))
    expect(onPromote).toHaveBeenCalledTimes(1)
  })
})

describe('ResultsPanel — VALIDATED', () => {
  it('does not suppress PnL and offers no promote CTA', () => {
    const onPromote = vi.fn()
    render(<ResultsPanel result={makeResult('VALIDATED')} onPromote={onPromote} />)

    expect(screen.queryByText(/Re-run with the Validación preset/)).toBeNull()
    expect(screen.queryByText('not meaningful')).toBeNull()
    // The trustworthy headline explains this is promotable.
    expect(screen.getByText('Trustworthy for promotion')).toBeInTheDocument()
  })
})

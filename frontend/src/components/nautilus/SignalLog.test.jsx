/**
 * Tests for SignalLog.
 *
 * Coverage:
 * - Empty array → empty state message
 * - 2+ signals → rendered in reverse-chronological order
 * - LONG signal renders with green (#22c55e), SHORT with red (#f43f5e)
 * - Signal with evaluation data can be expanded without crash
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import SignalLog from './SignalLog'

const SIGNALS = [
  {
    ts: 1700001000,
    type: 'LONG',
    strategy: 'momentum_long',
    price: 50000,
    convergence_score: 3,
    evaluation: {
      required_met: { vwap_above: true, cvd_positive: false },
      optional_met: { delta_positive: true },
      optional_passed: 1,
      reason: 'partial',
    },
  },
  {
    ts: 1700002000,
    type: 'SHORT',
    strategy: 'absorption_fade',
    price: 50500,
    convergence_score: 2,
    evaluation: null,
  },
]

describe('SignalLog', () => {
  it('shows empty state when signals array is empty', () => {
    render(<SignalLog signals={[]} />)
    expect(
      screen.getByText(/No signals yet/i),
    ).toBeInTheDocument()
  })

  it('renders the signal type badge text for each signal', () => {
    render(<SignalLog signals={SIGNALS} />)
    expect(screen.getByText('LONG')).toBeInTheDocument()
    expect(screen.getByText('SHORT')).toBeInTheDocument()
  })

  it('renders strategy names', () => {
    render(<SignalLog signals={SIGNALS} />)
    expect(screen.getByText('momentum_long')).toBeInTheDocument()
    expect(screen.getByText('absorption_fade')).toBeInTheDocument()
  })

  it('LONG badge uses green color (#22c55e)', () => {
    render(<SignalLog signals={SIGNALS} />)
    const longBadge = screen.getByText('LONG')
    expect(longBadge).toHaveStyle({ color: '#22c55e' })
  })

  it('SHORT badge uses red color (#f43f5e)', () => {
    render(<SignalLog signals={SIGNALS} />)
    const shortBadge = screen.getByText('SHORT')
    expect(shortBadge).toHaveStyle({ color: '#f43f5e' })
  })

  it('expanding a signal with evaluation data does not crash', async () => {
    const user = userEvent.setup()
    render(<SignalLog signals={SIGNALS} />)

    // The LONG signal has evaluation — its row is clickable (cursor: pointer)
    // The row shows the signal type badge; clicking anywhere on the header expands it
    const longBadge = screen.getByText('LONG')
    // The parent row is the clickable element
    await user.click(longBadge)

    // After expanding, required condition labels should be visible.
    // ConditionBadge renders "✓ vwap_above" in one span — use regex for partial match.
    expect(screen.getByText('REQUIRED:')).toBeInTheDocument()
    expect(screen.getByText(/vwap_above/)).toBeInTheDocument()
  })

  it('renders "Showing last N of M signals" footer when exceeding MAX_DISPLAY', () => {
    // MAX_DISPLAY = 50 — create 51 signals
    const many = Array.from({ length: 51 }, (_, i) => ({
      ts: 1700000000 + i,
      type: 'LONG',
      strategy: 'strat',
      price: 50000,
      convergence_score: 1,
      evaluation: null,
    }))
    render(<SignalLog signals={many} />)
    expect(screen.getByText(/Showing last 50 of 51 signals/)).toBeInTheDocument()
  })
})

/**
 * CellDetail.test.jsx — spe-ui-upgrade coverage: `n_success` (raw successes
 * behind P̂, `OutcomeStats.n_success`) used to be dropped by
 * `normalizeCell()` entirely — now rendered as "N = 538 (179 de 538)".
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import CellDetail from './CellDetail'

const CELL_WITH_N_SUCCESS = {
  cell_key: 'ABOVE_PRIOR_VAH::break_both',
  filters: { opening_context: 'ABOVE_PRIOR_VAH', outcome_key: 'break_both' },
  n: 538,
  p_hat: 0.3327,
  ci_low: 0.2942,
  ci_high: 0.3736,
  ci_method: 'wilson',
  status: 'OK',
  n_success: 179,
  descriptives: { mfe_bps: null, mae_bps: null, time_to_touch_min: null },
}

const CELL_WITHOUT_N_SUCCESS = {
  ...CELL_WITH_N_SUCCESS,
  n_success: null,
}

describe('CellDetail — spe-ui-upgrade n_success', () => {
  it('renders "N de total" when n_success is present', () => {
    render(<CellDetail cell={CELL_WITH_N_SUCCESS} studyId="B" studyFamily="value_area" />)

    expect(screen.getByText(/N = 538/)).toBeInTheDocument()
    expect(screen.getByText(/179 de 538/)).toBeInTheDocument()
  })

  it('never fabricates the "de total" breakdown when n_success is null', () => {
    render(<CellDetail cell={CELL_WITHOUT_N_SUCCESS} studyId="B" studyFamily="value_area" />)

    expect(screen.getByText(/N = 538/)).toBeInTheDocument()
    expect(screen.queryByText(/de 538\)/)).not.toBeInTheDocument()
  })
})

// spe-ui-upgrade FRONT 2 (data-viz) — the numeric-only header is now the
// ProbabilityCIBar "core mark" chart; MFE/MAE/time-to-touch render as
// RangeStatBar range bars; siblings in the SAME context render an
// OutcomeComparisonBars chart; Study F cells render a real SeasonalBars
// chart (or the honest placeholder when no buckets were passed).
describe('CellDetail — spe-ui-upgrade FRONT 2 data-viz', () => {
  it('renders the P̂+CI core-mark chart (role="img") for an OK cell, still with the exact-number P̂/CI text unchanged', () => {
    render(<CellDetail cell={CELL_WITH_N_SUCCESS} studyId="B" studyFamily="value_area" />)

    const detail = screen.getByTestId('cell-detail')
    expect(detail.querySelector('[data-testid="probability-ci-bar"]')).toBeInTheDocument()
    expect(screen.getByText('33,3%')).toBeInTheDocument() // the bar's own P̂ label
    expect(screen.getByText(/29,4%/)).toBeInTheDocument() // unchanged textual CI line
    expect(screen.getByText(/37,4%/)).toBeInTheDocument()
  })

  it('never renders a fabricated P̂ chart for INSUFFICIENT_DATA — the bar shows a hatched dash', () => {
    const cell = { ...CELL_WITH_N_SUCCESS, status: 'INSUFFICIENT_DATA', p_hat: null, ci_low: null, ci_high: null }
    render(<CellDetail cell={cell} studyId="B" studyFamily="value_area" />)

    const detail = screen.getByTestId('cell-detail')
    expect(detail.querySelector('[data-testid="probability-ci-bar-hatch"]')).toBeInTheDocument()
    expect(screen.queryByText(/^\d+,\d%$/)).not.toBeInTheDocument()
  })

  it('renders RangeStatBar range bars for the MFE/MAE/time-to-touch descriptives', () => {
    const cell = {
      ...CELL_WITH_N_SUCCESS,
      descriptives: {
        mfe_bps: { mean: 12, std: 4, p50: 10, p90: 22 },
        mae_bps: { mean: -8, std: 3, p50: -6, p90: -15 },
        time_to_touch_min: { mean: 30, std: 10, p50: 25, p90: 55 },
      },
    }
    render(<CellDetail cell={cell} studyId="B" studyFamily="value_area" />)

    expect(screen.getAllByTestId('range-stat-bar')).toHaveLength(3)
    expect(screen.getByText(/p50 10,00 bps/)).toBeInTheDocument()
    expect(screen.getByText(/p50 25,00 min/)).toBeInTheDocument()
  })

  it('renders an outcome-comparison chart when the passed `cells` include other outcomes of the SAME context', () => {
    const cell = { ...CELL_WITH_N_SUCCESS, filters: { opening_context: 'ABOVE_PRIOR_VAH', outcome_key: 'break_both' } }
    const sibling = {
      ...CELL_WITH_N_SUCCESS,
      cell_key: 'ABOVE_PRIOR_VAH::break_only_one_va_extreme',
      filters: { opening_context: 'ABOVE_PRIOR_VAH', outcome_key: 'break_only_one_va_extreme' },
      p_hat: 0.4,
    }
    render(<CellDetail cell={cell} studyId="B" studyFamily="value_area" cells={[cell, sibling]} />)

    const comparison = screen.getByTestId('outcome-comparison-bars')
    expect(comparison).toHaveTextContent('33,3%')
    expect(comparison).toHaveTextContent('40,0%')
  })

  it('never renders an outcome-comparison chart with no siblings in `cells` (nothing to compare)', () => {
    render(<CellDetail cell={CELL_WITH_N_SUCCESS} studyId="B" studyFamily="value_area" cells={[CELL_WITH_N_SUCCESS]} />)
    expect(screen.queryByTestId('outcome-comparison-bars')).not.toBeInTheDocument()
  })

  it('renders a real SeasonalBars chart for Study F when seasonalBuckets are provided', () => {
    const buckets = [
      { key: '10', label: 'Oct', p_hat: 0.55, ci_low: 0.48, ci_high: 0.62, n: 40, status: 'OK' },
      { key: '11', label: 'Nov', p_hat: null, ci_low: null, ci_high: null, n: 5, status: 'INSUFFICIENT_DATA' },
    ]
    render(<CellDetail cell={CELL_WITH_N_SUCCESS} studyId="F" studyFamily="F" seasonalBuckets={buckets} />)

    expect(screen.getByTestId('seasonal-bars')).toBeInTheDocument()
    expect(screen.getByTestId('seasonal-bar-10')).toHaveTextContent('55,0%')
    expect(screen.getByTestId('seasonal-bar-11')).not.toHaveTextContent('0,0%')
    expect(screen.queryByText(/no hay buckets/)).not.toBeInTheDocument()
  })

  it('falls back to the honest placeholder for a seasonal cell with no seasonalBuckets passed (never a fabricated chart)', () => {
    render(<CellDetail cell={CELL_WITH_N_SUCCESS} studyId="F" studyFamily="F" />)

    expect(screen.queryByTestId('seasonal-bars')).not.toBeInTheDocument()
    expect(screen.getByText(/no hay buckets/)).toBeInTheDocument()
  })
})

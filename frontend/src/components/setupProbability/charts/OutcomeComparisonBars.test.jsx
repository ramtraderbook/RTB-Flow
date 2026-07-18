/**
 * OutcomeComparisonBars.test.jsx — spe-ui-upgrade FRONT 2 (data-viz)
 * coverage: one grouped P̂ bar per outcome of the same context, and NO
 * comparison at all with fewer than 2 outcomes (nothing to compare).
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import OutcomeComparisonBars from './OutcomeComparisonBars'

const ITEMS = [
  { key: 'break_both', label: 'romper ambos extremos de la VA', p_hat: 0.33, ci_low: 0.29, ci_high: 0.37, n: 538, status: 'OK' },
  {
    key: 'break_only_one_va_extreme',
    label: 'romper solo un extremo de la VA',
    p_hat: 0.4,
    ci_low: 0.36,
    ci_high: 0.44,
    n: 538,
    status: 'OK',
  },
  { key: 'walks_va_end_to_end', label: 'recorrer la VA de punta a punta', p_hat: 0.1, ci_low: 0.08, ci_high: 0.13, n: 538, status: 'OK' },
]

describe('OutcomeComparisonBars', () => {
  it('renders one bar per outcome so they can be compared at a glance', () => {
    render(<OutcomeComparisonBars items={ITEMS} title="Comparación" />)

    expect(screen.getByText('Comparación')).toBeInTheDocument()
    expect(screen.getByTestId('outcome-comparison-break_both')).toHaveTextContent('33,0%')
    expect(screen.getByTestId('outcome-comparison-break_only_one_va_extreme')).toHaveTextContent('40,0%')
    expect(screen.getByTestId('outcome-comparison-walks_va_end_to_end')).toHaveTextContent('10,0%')
  })

  it('renders nothing with fewer than 2 outcomes (nothing to compare)', () => {
    const { container } = render(<OutcomeComparisonBars items={[ITEMS[0]]} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('renders nothing with an empty items list', () => {
    const { container } = render(<OutcomeComparisonBars items={[]} />)
    expect(container).toBeEmptyDOMElement()
  })
})

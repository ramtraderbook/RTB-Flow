/**
 * SeasonalBars.test.jsx — spe-ui-upgrade FRONT 2 (data-viz) coverage: one
 * bar per Study F bucket, INSUFFICIENT_DATA buckets greyed/hatched and
 * NEVER rendered as a fabricated 0%, and no chart at all when there are no
 * buckets (never a fabricated empty chart).
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import SeasonalBars from './SeasonalBars'

const BUCKETS = [
  { key: '01', label: 'Ene', p_hat: 0.55, ci_low: 0.48, ci_high: 0.62, n: 40, status: 'OK' },
  { key: '02', label: 'Feb', p_hat: null, ci_low: null, ci_high: null, n: 5, status: 'INSUFFICIENT_DATA' },
]

describe('SeasonalBars', () => {
  it('renders one bar per bucket with its label and P̂', () => {
    render(<SeasonalBars buckets={BUCKETS} title="Por mes" />)

    expect(screen.getByText('Por mes')).toBeInTheDocument()
    expect(screen.getByTestId('seasonal-bar-01')).toHaveTextContent('Ene')
    expect(screen.getByTestId('seasonal-bar-01')).toHaveTextContent('55,0%')
    expect(screen.getByTestId('seasonal-bar-02')).toHaveTextContent('Feb')
  })

  it('never renders a fabricated 0,0% for an INSUFFICIENT_DATA bucket — greys/hatches it instead', () => {
    render(<SeasonalBars buckets={BUCKETS} />)

    const insufficientBar = screen.getByTestId('seasonal-bar-02')
    expect(insufficientBar).not.toHaveTextContent('0,0%')
    expect(insufficientBar).toHaveTextContent('—')
    expect(insufficientBar.querySelector('[data-testid="probability-ci-bar-hatch"]')).toBeInTheDocument()
  })

  it('renders nothing when there are no buckets (never fabricates an empty chart)', () => {
    const { container } = render(<SeasonalBars buckets={[]} />)
    expect(container).toBeEmptyDOMElement()
  })
})

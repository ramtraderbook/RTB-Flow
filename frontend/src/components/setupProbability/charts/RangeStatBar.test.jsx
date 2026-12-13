/**
 * RangeStatBar.test.jsx — spe-ui-upgrade FRONT 2 (data-viz) coverage: the
 * MFE/MAE/time-to-touch range bar renders EXACTLY the 4 summary stats it is
 * given (p50 dot, p90 whisker end, mean tick) and never fabricates a bar
 * when the stat is absent.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import RangeStatBar from './RangeStatBar'

describe('RangeStatBar', () => {
  it('renders p50/p90 markers and their exact values for a populated stat', () => {
    render(<RangeStatBar stat={{ mean: 12, std: 4, p50: 10, p90: 22 }} unit="bps" label="MFE" />)

    expect(screen.getByTestId('range-stat-bar-p50-mark')).toBeInTheDocument()
    expect(screen.getByTestId('range-stat-bar-p50-mark').style.background).toBe('rgb(167, 139, 250)')
    expect(screen.getByTestId('range-stat-bar-std-band')).toHaveAttribute('fill', '#a78bfa')
    expect(screen.getByTestId('range-stat-bar-p90-mark')).toBeInTheDocument()
    expect(screen.getByTestId('range-stat-bar-mean-mark')).toBeInTheDocument()
    expect(screen.getByText(/p50 10,00 bps/)).toBeInTheDocument()
    expect(screen.getByText(/p90 22,00 bps/)).toBeInTheDocument()

    const el = screen.getByRole('img')
    const ariaLabel = el.getAttribute('aria-label')
    expect(ariaLabel).toContain('media 12,00 bps')
    expect(ariaLabel).toContain('desvío 4,00 bps')
  })

  it('never fabricates a bar when the stat is absent — renders an honest empty dash', () => {
    render(<RangeStatBar stat={null} unit="bps" label="MAE" />)

    expect(screen.getByTestId('range-stat-bar-empty')).toHaveTextContent('—')
    expect(screen.queryByTestId('range-stat-bar-p50-mark')).not.toBeInTheDocument()
    expect(screen.queryByTestId('range-stat-bar')).not.toBeInTheDocument()
  })

  it('never fabricates a p90 whisker when p90 is null even if other stats exist', () => {
    render(<RangeStatBar stat={{ mean: 5, std: 1, p50: 5, p90: null }} unit="bps" />)

    expect(screen.getByTestId('range-stat-bar-p50-mark')).toBeInTheDocument()
    expect(screen.queryByTestId('range-stat-bar-p90-mark')).not.toBeInTheDocument()
    expect(screen.getByText(/p90 —/)).toBeInTheDocument()
  })
})

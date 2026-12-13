/**
 * ProbabilityCIBar.test.jsx — spe-ui-upgrade FRONT 2 (data-viz) coverage:
 * the P̂+CI "core mark" renders the bar + whisker for an OK cell (with an
 * aria-label carrying the exact P̂/N/CI for the hover tooltip) and NEVER
 * fabricates a bar/numeric label for INSUFFICIENT_DATA — a grey/hatched
 * placeholder instead.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import ProbabilityCIBar, { formatProbability } from './ProbabilityCIBar'

describe('ProbabilityCIBar', () => {
  it('formatProbability formats P̂ in European locale (62,0%)', () => {
    expect(formatProbability(0.62)).toBe('62,0%')
    expect(formatProbability(null)).toBe('—')
  })

  it('renders the bar with a P̂% direct label and an aria-label carrying P̂/N/CI', () => {
    render(<ProbabilityCIBar pHat={0.62} ciLow={0.55} ciHigh={0.68} n={120} status="OK" label="Test" />)

    expect(screen.getByText('62,0%')).toBeInTheDocument()
    expect(screen.getByRole('img').querySelector('rect[width="62"]')).toHaveAttribute('fill', '#a78bfa')
    const el = screen.getByRole('img')
    const ariaLabel = el.getAttribute('aria-label')
    expect(ariaLabel).toContain('62,0%')
    expect(ariaLabel).toContain('N=120')
    expect(ariaLabel).toContain('55,0%')
    expect(ariaLabel).toContain('68,0%')
    expect(ariaLabel).toContain('Test')
  })

  it('never fabricates a bar or a numeric label for INSUFFICIENT_DATA — renders a hatched placeholder instead', () => {
    render(<ProbabilityCIBar pHat={null} ciLow={null} ciHigh={null} n={3} status="INSUFFICIENT_DATA" label="Thin" />)

    expect(screen.getByText('—')).toBeInTheDocument()
    expect(screen.queryByText(/^\d+,\d%$/)).not.toBeInTheDocument()
    expect(screen.getByTestId('probability-ci-bar-hatch')).toBeInTheDocument()
  })

  it('never renders "0,0%" for an INSUFFICIENT_DATA/null P̂ (honest dash, not a fabricated zero)', () => {
    render(<ProbabilityCIBar pHat={null} status="INSUFFICIENT_DATA" />)
    expect(screen.queryByText('0,0%')).not.toBeInTheDocument()
  })
})

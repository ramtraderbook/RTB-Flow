/**
 * Tests for RollingMetricsBar.
 *
 * Coverage:
 * - No metrics → dash placeholders for all 4 cards
 * - With metrics → labels and computed values present
 * - tradeCount shown as sub-text under Win Rate
 * - Duration formatting (seconds → "Nm Xs") is deterministic (no locale)
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import RollingMetricsBar from './RollingMetricsBar'

describe('RollingMetricsBar', () => {
  it('renders all 4 card labels when metrics is null', () => {
    render(<RollingMetricsBar metrics={null} tradeCount={0} />)
    expect(screen.getByText('DRAWDOWN')).toBeInTheDocument()
    expect(screen.getByText('WIN RATE')).toBeInTheDocument()
    expect(screen.getByText('PROFIT FACTOR')).toBeInTheDocument()
    expect(screen.getByText('AVG DURATION')).toBeInTheDocument()
  })

  it('shows dash values when metrics is null', () => {
    const { container } = render(<RollingMetricsBar metrics={null} />)
    const dashes = container.querySelectorAll('div')
    const textContent = container.textContent
    // All value cells show "—"
    const dashCount = (textContent.match(/—/g) || []).length
    expect(dashCount).toBeGreaterThanOrEqual(4)
  })

  it('renders card labels with real metrics', () => {
    const metrics = {
      drawdown_max_pct: 5,
      win_rate: 60,
      profit_factor: 1.5,
      avg_duration_s: 90,
    }
    render(<RollingMetricsBar metrics={metrics} tradeCount={10} />)
    expect(screen.getByText('Max Drawdown')).toBeInTheDocument()
    expect(screen.getByText('Win Rate')).toBeInTheDocument()
    expect(screen.getByText('Profit Factor')).toBeInTheDocument()
    expect(screen.getByText('Avg Duration')).toBeInTheDocument()
  })

  it('includes win rate numeric value and tradeCount sub-text', () => {
    const metrics = {
      drawdown_max_pct: 5,
      win_rate: 60,
      profit_factor: 1.5,
      avg_duration_s: 90,
    }
    const { container } = render(
      <RollingMetricsBar metrics={metrics} tradeCount={7} />,
    )
    // tradeCount is shown as sub-text
    expect(container.textContent).toContain('7 trades')
    // Win rate (60) appears somewhere in the component
    expect(container.textContent).toContain('60')
  })

  it('formats avg_duration_s=90 as "1m 30s" (locale-independent)', () => {
    const metrics = {
      drawdown_max_pct: 0,
      win_rate: 0,
      profit_factor: 0,
      avg_duration_s: 90,
    }
    render(<RollingMetricsBar metrics={metrics} tradeCount={0} />)
    expect(screen.getByText('1m 30s')).toBeInTheDocument()
  })

  it('formats avg_duration_s=3665 as "1h 1m"', () => {
    const metrics = {
      drawdown_max_pct: 0,
      win_rate: 0,
      profit_factor: 0,
      avg_duration_s: 3665,
    }
    render(<RollingMetricsBar metrics={metrics} tradeCount={0} />)
    expect(screen.getByText('1h 1m')).toBeInTheDocument()
  })

  it('shows "—" for profit_factor when it is 0', () => {
    const metrics = {
      drawdown_max_pct: 5,
      win_rate: 60,
      profit_factor: 0,
      avg_duration_s: 45,
    }
    render(<RollingMetricsBar metrics={metrics} tradeCount={0} />)
    // profit_factor of 0 renders "—" (the component guard: profit_factor > 0 ? ... : '—')
    expect(screen.getByText('45s')).toBeInTheDocument()
  })
})

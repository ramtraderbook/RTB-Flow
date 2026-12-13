/**
 * Tests for OHLCChart.
 *
 * Coverage:
 * - Empty bars → "Waiting for price data..." placeholder
 * - With bars → chart container (LineChart stub) renders without crash
 * - Empty indicators prop does not crash
 * - Short data (1 bar) → no crash
 *
 * Mocks:
 * - recharts → ResponsiveContainer passes children through, LineChart renders a
 *   div[data-testid="linechart"]. All other recharts primitives return null.
 *   This avoids the jsdom ResizeObserver / width=0 issues with ResponsiveContainer.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import OHLCChart from './OHLCChart'

vi.mock('recharts', () => ({
  ResponsiveContainer: ({ children }) => <>{children}</>,
  LineChart: ({ children }) => (
    <div data-testid="linechart">{children}</div>
  ),
  Line: () => null,
  XAxis: () => null,
  YAxis: () => null,
  Tooltip: ({ content }) => {
    const Component = content.type
    return <Component active payload={[{ payload: { ts_ms: 1700000000000, open: 50000, high: 50200, low: 49900, close: 50100, vwap: 50050 } }]} />
  },
  ReferenceLine: () => null,
  CartesianGrid: () => null,
  Legend: () => null,
  ComposedChart: ({ children }) => <div>{children}</div>,
  Area: () => null,
  Bar: () => null,
}))

const MOCK_BARS = [
  { ts_ms: 1700000000000, open: 50000, high: 50200, low: 49900, close: 50100, vwap: 50050, vpoc_4h: 50000, vah_4h: 50200, val_4h: 49900 },
  { ts_ms: 1700000300000, open: 50100, high: 50400, low: 50000, close: 50300, vwap: 50150, vpoc_4h: 50000, vah_4h: 50200, val_4h: 49900 },
  { ts_ms: 1700000600000, open: 50300, high: 50500, low: 50200, close: 50450, vwap: 50200, vpoc_4h: 50100, vah_4h: 50300, val_4h: 50000 },
]

describe('OHLCChart', () => {
  it('shows "Waiting for price data..." when bars is empty', () => {
    render(<OHLCChart bars={[]} indicators={{}} />)
    expect(screen.getByText('Waiting for price data...')).toBeInTheDocument()
  })

  it('does not show placeholder when bars are provided', () => {
    render(<OHLCChart bars={MOCK_BARS} indicators={{}} />)
    expect(
      screen.queryByText('Waiting for price data...'),
    ).not.toBeInTheDocument()
  })

  it('renders the LineChart stub when bars are provided', () => {
    render(<OHLCChart bars={MOCK_BARS} indicators={{}} />)
    expect(screen.getByTestId('linechart')).toBeInTheDocument()
  })

  it('uses Neural tooltip chrome without changing price colors', () => {
    render(<OHLCChart bars={MOCK_BARS} />)
    const high = screen.getByText(/^H:/)
    expect(high.parentElement.style.background).toBe('var(--color-panel-alt)')
    expect(high.style.color).toBe('rgb(34, 197, 94)')
    expect(screen.getByText(/^L:/).style.color).toBe('rgb(244, 63, 94)')
  })

  it('does not crash with empty indicators object', () => {
    expect(() =>
      render(<OHLCChart bars={MOCK_BARS} indicators={{}} />),
    ).not.toThrow()
  })

  it('does not crash with a single bar', () => {
    expect(() =>
      render(<OHLCChart bars={[MOCK_BARS[0]]} indicators={{}} />),
    ).not.toThrow()
    // Single bar → still shows chart (not the empty placeholder)
    expect(screen.getByTestId('linechart')).toBeInTheDocument()
  })

  it('does not crash with indicators from snapshot', () => {
    const indicators = {
      vwap_session: 50100,
      vpoc_4h: 50000,
      vah_4h: 50200,
      val_4h: 49900,
    }
    expect(() =>
      render(<OHLCChart bars={MOCK_BARS} indicators={indicators} />),
    ).not.toThrow()
  })

  it('renders empty state when no props provided (defaults)', () => {
    render(<OHLCChart />)
    expect(screen.getByText('Waiting for price data...')).toBeInTheDocument()
  })
})

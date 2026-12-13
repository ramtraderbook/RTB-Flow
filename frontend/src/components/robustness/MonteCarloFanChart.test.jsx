import { describe, it, expect, beforeAll } from 'vitest'
import { readFileSync } from 'fs'
import path from 'path'
import { fileURLToPath } from 'url'
import { render, screen } from '@testing-library/react'
import MonteCarloFanChart from './MonteCarloFanChart'

const __dirname = path.dirname(fileURLToPath(import.meta.url))

// Recharts' ResponsiveContainer needs ResizeObserver + non-zero element
// dimensions to render its children (ReferenceLine label, Area, etc.) in
// jsdom, which has neither by default.
beforeAll(() => {
  global.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, value: 500 })
  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: 200 })
  HTMLElement.prototype.getBoundingClientRect = () => ({
    width: 500, height: 200, top: 0, left: 0, bottom: 200, right: 500, x: 0, y: 0, toJSON() {},
  })
})

const fullMontecarlo = {
  null_sharpe_mean: 0.5,
  null_sharpe_std: 0.2,
  observed_sharpe: 1.1,
  percentile_rank: 92.3,
  p_value: 0.02,
  maxdd_p95: -0.15,
  maxdd_p99: -0.22,
  n_permutations: 10000,
  method: 'trade_order_permutation',
}

describe('MonteCarloFanChart', () => {
  it('renders with full montecarlo payload -> caption matches /null distribution/i', () => {
    render(<MonteCarloFanChart montecarlo={fullMontecarlo} />)
    expect(screen.getByText(/distribución nula/i)).toBeInTheDocument()
  })

  it('renders percentile_rank / p_value formatted values in the DOM', () => {
    render(<MonteCarloFanChart montecarlo={fullMontecarlo} />)
    expect(screen.getByText(/92,30/)).toBeInTheDocument()
    expect(screen.getByText(/0,0200/)).toBeInTheDocument()
  })

  it('renders Neural grid and axis borders while preserving the data band and observed line', () => {
    const { container } = render(<MonteCarloFanChart montecarlo={fullMontecarlo} />)
    expect(container.querySelector('.recharts-cartesian-grid line')).toHaveAttribute('stroke', 'var(--color-border)')
    expect(container.querySelector('.recharts-xAxis .recharts-cartesian-axis-line')).toHaveAttribute('stroke', 'var(--color-border)')
    expect(container.querySelector('.recharts-yAxis .recharts-cartesian-axis-line')).toHaveAttribute('stroke', 'var(--color-border)')
    expect(container.querySelector('.recharts-area-area[fill="#818cf8"]')).toBeInTheDocument()
    expect(container.querySelector('.recharts-reference-line-line')).toHaveAttribute('stroke', '#22d3ee')
  })

  it('renders the OBSERVED reference label', () => {
    render(<MonteCarloFanChart montecarlo={fullMontecarlo} />)
    expect(screen.getByText('OBSERVED')).toBeInTheDocument()
  })

  it('empty/null montecarlo prop renders empty-state without throwing', () => {
    render(<MonteCarloFanChart montecarlo={null} />)
    expect(screen.getByText(/Sin resultado Monte Carlo/i)).toBeInTheDocument()
  })

  it('static-string check: forbidden phrases are absent from the component source', () => {
    const filePath = path.join(__dirname, 'MonteCarloFanChart.tsx')
    const source = readFileSync(filePath, 'utf-8')
    expect(source).not.toMatch(/equity path|fan of trajector/i)
  })

  it('G9 — discloses that the drawn Sharpe band is order-invariant and the real test statistic is MaxDD', () => {
    render(<MonteCarloFanChart montecarlo={fullMontecarlo} />)
    expect(screen.getByText(/invariante al orden/i)).toBeInTheDocument()
    expect(screen.getByText(/max drawdown/i)).toBeInTheDocument()
  })
})

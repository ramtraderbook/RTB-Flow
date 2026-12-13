import { expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import EquityCurveChart from './EquityCurveChart'

vi.mock('recharts', () => ({
  ResponsiveContainer: ({ children }: any) => <div>{children}</div>,
  LineChart: ({ children, data }: any) => <div data-testid="chart" data-count={data.length}>{children}</div>,
  Line: () => null, XAxis: () => null, YAxis: () => null, CartesianGrid: () => null,
  Tooltip: () => null, ReferenceLine: () => null,
}))

it('labels absent equity data without drawing a synthetic series', () => {
  render(<EquityCurveChart curve={[]} />)
  expect(screen.getByText('Sin datos · requiere backend')).toBeInTheDocument()
  expect(screen.queryByTestId('chart')).not.toBeInTheDocument()
})

it('preserves the actual series when provided', () => {
  render(<EquityCurveChart curve={[[1700000000000, 1000], [1700000100000, 1002]]} />)
  expect(screen.getByTestId('chart')).toHaveAttribute('data-count', '2')
  expect(screen.queryByText('Sin datos · requiere backend')).not.toBeInTheDocument()
})

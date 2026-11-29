import { it, expect } from 'vitest'
import { render, screen, within, fireEvent } from '@testing-library/react'
import PerformanceReport from './PerformanceReport'

const data = { replay: { verdict: 'PASS', window: { from: '2026-01-01', to: '2026-02-01' }, execution: {}, metrics: { total_pnl_haircut: 1234.5, total_trades: 2 }, breakdowns: {}, equity: { status: 'snapshot_verified', points: [{ t: 1, equity: 1000 }, { t: 2, equity: 1100 }] }, trades: { status: 'source_bound', total: 1, rows: [{ side: 'LONG', pnl_net: 42, exit_reason: 'stop_loss' }] } }, wfo: { verdict: 'PASS', summary: {}, folds: [{ fold_id: 'fold1', decay_pct: .2, is_metrics: {}, oos_metrics: {} }] }, oos: { status: 'consumed', verdict: 'PASS', metrics: { total_pnl: 10, oos_from: '2026-05-01' } } }
it('shows formatted replay evidence, equity, trades and folds without OOS dates', () => {
  const { container } = render(<PerformanceReport data={data} />)
  expect(screen.getAllByText('1.234,50').length).toBeGreaterThan(0)
  expect(container.querySelector('svg path')).toBeTruthy()
  expect(screen.getByText('LONG')).toBeInTheDocument()
  expect(screen.getByText('fold1')).toBeInTheDocument()
  expect(within(screen.getByLabelText('OOS')).queryByText(/2026-05-01/)).not.toBeInTheDocument()
})
it('does not render date-like strings in OOS even in unexpected fields', () => {
  render(<PerformanceReport data={{ ...data, oos: { status: '2030-01-02', verdict: '2031-03-04', metrics: { total_pnl: 12, oos_from: '2032-05-06' } } }} />)
  expect(screen.getByLabelText('OOS').textContent).not.toMatch(/\d{4}-\d{2}-\d{2}/)
})
it('spaces chart positions by timestamps, not point index', () => {
  const { container } = render(<PerformanceReport data={{ ...data, replay: { ...data.replay, equity: { ...data.replay.equity, initial_capital: 1000, points: [{ t: 0, equity: 1000 }, { t: 1, equity: 1050 }, { t: 10, equity: 1100 }] } } }} />)
  const path = container.querySelector('path[data-series="equity"]')
  expect(path.getAttribute('d')).toMatch(/L\s+80\s/)
  expect(container.querySelector('[data-baseline="initial-capital"]')).toBeTruthy()
})
it('labels metrics in Spanish, formats counts as integers and exposes a single OOS absence', () => {
  render(<PerformanceReport data={{ ...data, oos: null, replay: { ...data.replay, metrics: { total_trades: 185, total_pnl: -1234.5, avg_duration_seconds: 3060 } } }} />)
  const operations = screen.getByRole('heading', { name: 'Operaciones y duración' }).closest('section')
  expect(within(operations).getByText('185')).toBeInTheDocument()
  expect(within(operations).getByText('Duración media')).toBeInTheDocument()
  expect(within(operations).getByText('51m')).toBeInTheDocument()
  expect(screen.getByText('PnL neto (USD)')).toBeInTheDocument()
  expect(screen.getByLabelText('OOS')).toHaveTextContent('OOS no ejecutado — la ventana reservada sigue sellada')
  expect(within(screen.getByLabelText('OOS')).queryByRole('table')).not.toBeInTheDocument()
})
it('renders translated breakdown and execution values', () => {
  render(<PerformanceReport data={{ ...data, replay: { ...data.replay, execution: { execution_mode: 'nautilus_trade_fill', exit_model: 'native_bracket', slippage_pct: .2 }, breakdowns: { by_exit_reason: { max_hold_time: { count: 4, win_rate: 50, total_pnl: -25, avg_pnl: -6.25, avg_duration_seconds: 3600 } } } } }} />)
  expect(screen.getByText('Replay Nautilus (SimulatedExchange)')).toBeInTheDocument()
  expect(screen.getByText('Brackets nativos intrabar')).toBeInTheDocument()
  expect(screen.getByText('0,20%')).toBeInTheDocument()
  const breakdown = screen.getByText('Tiempo máximo').closest('tr')
  expect(within(breakdown).getByText('4')).toBeInTheDocument()
  expect(within(breakdown).getByText('1h 0m')).toBeInTheDocument()
  expect(within(breakdown).getByText(/-25,00/)).toHaveClass('report-negative')
})
it('hides null trade columns and expands 25 rows by 50', () => {
  const rows = Array.from({ length: 80 }, (_, i) => ({ ...data.replay.trades.rows[0], side: `SIDE${i}`, quantity: null, pnl_pct: null }))
  render(<PerformanceReport data={{ ...data, replay: { ...data.replay, trades: { ...data.replay.trades, rows } } }} />)
  const table = screen.getByRole('table', { name: 'Operaciones' })
  expect(within(table).queryByText('Cantidad')).not.toBeInTheDocument()
  expect(within(table).queryByText('PnL %')).not.toBeInTheDocument()
  expect(within(table).getAllByRole('row')).toHaveLength(26)
  fireEvent.click(screen.getByRole('button', { name: 'Ver más' }))
  expect(within(table).getAllByRole('row')).toHaveLength(76)
})
it('reports unavailable equity honestly', () => {
  render(<PerformanceReport data={{ ...data, replay: { ...data.replay, equity: { status: 'unavailable', points: [] } } }} />)
  expect(screen.getByText(/Curva de equity: No disponible/)).toBeInTheDocument()
})

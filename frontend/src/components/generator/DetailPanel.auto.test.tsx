import { expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import DetailPanel from './DetailPanel'

const strategy = {
  id: 42, strategy_name: 'Alpha', direction: 'LONG', timeframe: '5m', result_class: 'SCREENING',
  profit_factor: 1.25, yaml_content: 'name: Alpha', fitness_json: {},
}

it('labels AUTO screening detail and returns to results without removing existing actions', () => {
  const onClose = vi.fn()
  render(<DetailPanel strategy={strategy} onClose={onClose} />)
  const back = screen.getByRole('button', { name: '← Volver a resultados' })
  const header = within(back.closest('header')!)
  expect(header.getByText('Alpha')).toBeInTheDocument()
  expect(header.getByText('Cribado aprox.')).toBeInTheDocument()
  expect(header.getByText('LONG')).toBeInTheDocument()
  expect(header.getByText('5m')).toBeInTheDocument()
  const screening = screen.getByRole('region', { name: 'Cribado (aproximado)' })
  expect(screening).toHaveTextContent('aprox. (Cribado)')
  expect(screening).toHaveTextContent('no es aprobación financiera')
  expect(screen.queryByText('Las métricas del Cribado son aproximadas y no constituyen aprobación financiera.')).not.toBeInTheDocument()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Cribado aproximado' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent('Las métricas del Cribado son aproximadas y no constituyen aprobación financiera.')
  fireEvent.blur(screen.getByRole('button', { name: 'Ayuda: Cribado aproximado' }))
  expect(within(screening).getByText('1,25')).toBeInTheDocument()
  expect(screen.getByRole('region', { name: 'Equity Curve' })).toHaveTextContent('aprox. (Cribado)')
  expect(screen.getByRole('button', { name: 'Ver operaciones' })).toBeInTheDocument()
  for (const name of ['Copiar', 'Descargar YAML', 'Save en Prod', 'Cerrar']) expect(screen.getByRole('button', { name })).toBeInTheDocument()
  expect(screen.queryByRole('region', { name: 'Replay Nautilus (fresco)' })).not.toBeInTheDocument()
  fireEvent.click(back)
  expect(onClose).toHaveBeenCalledOnce()
})

it('keeps fresh Replay evidence separate from approximate metrics', () => {
  const replay_approval = { verdict: 'REJECTED', checks: [{ filter: 'min_pf', observed: 0.7, required: 1, comparison: '>=', passed: false }] }
  render(<DetailPanel strategy={{ ...strategy, fitness_json: { replay_approval } }} />)
  const screening = screen.getByRole('region', { name: 'Cribado (aproximado)' })
  const replay = screen.getByRole('region', { name: 'Replay Nautilus (fresco)' })
  expect(within(replay).getByTestId('replay-approval')).toHaveTextContent('RECHAZADA')
  expect(replay).toHaveTextContent('0,70')
  expect(screening).not.toHaveTextContent('0,70')
})

it('compares approximate screening against observed Replay checks without inventing missing metrics', () => {
  const replay_approval = { verdict: 'APPROVED', checks: [
    { filter: 'min_profit_factor', observed: 1.5, required: 1, comparison: '>=', passed: true },
    { filter: 'min_trades', observed: 0, required: 0, comparison: '>=', passed: true },
  ] }
  render(<DetailPanel strategy={{ ...strategy, fitness_json: { replay_approval } }} />)
  const table = screen.getByRole('table', { name: 'Comparación de métricas' })
  expect(table).toHaveTextContent('Cribado aprox.')
  expect(table).toHaveTextContent('Replay Nautilus')
  expect(screen.queryByText('Replay: valores observados en los filtros del veredicto; no implica rentabilidad.')).not.toBeInTheDocument()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Comparación de métricas' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent('Replay: valores observados en los filtros del veredicto; no implica rentabilidad.')
  fireEvent.blur(screen.getByRole('button', { name: 'Ayuda: Comparación de métricas' }))
  const pf = within(table).getByRole('row', { name: /Profit factor/ })
  expect(pf).toHaveTextContent('1,25')
  expect(pf).toHaveTextContent('1,50')
  const trades = within(table).getByRole('row', { name: /Operaciones/ })
  expect(trades).toHaveTextContent('0')
  expect(trades).toHaveTextContent('Sin datos · requiere backend')
})

it('marks undefined no-trade metrics in the detail panel while retaining fitness and trades', () => {
  render(<DetailPanel auto strategy={{ ...strategy, total_trades: 0, profit_factor: 0, win_rate: 0, max_drawdown_pct: 0, ret_dd_ratio: 0, stagnation_pct: 100, fitness_score: 0 }} />)
  const screening = screen.getByRole('region', { name: 'Cribado (aproximado)' })
  expect(within(screening).getAllByTitle('sin trades')).toHaveLength(5)
  expect(screening).toHaveTextContent('0,000')
})

it('shows AUTO rejection evidence and hides absent or zero counts', () => {
  const { rerender } = render(<DetailPanel auto strategy={{ ...strategy, fitness_json: { min_notional_rejections: { count: 14, min_notional_usdt: 100, max_attempted_notional_usdt: 50 } } }} />)
  expect(screen.getByText('14 entradas rechazadas por mínimo de 100 USDT')).toBeVisible()
  rerender(<DetailPanel auto strategy={{ ...strategy, fitness_json: { min_notional_rejections: { count: 0 } } }} />)
  expect(screen.queryByText(/entradas rechazadas por mínimo/)).not.toBeInTheDocument()
  rerender(<DetailPanel auto strategy={strategy} />)
  expect(screen.queryByText(/entradas rechazadas por mínimo/)).not.toBeInTheDocument()
})

it('shows missing backend data for absent equity, exits and YAML', () => {
  render(<DetailPanel strategy={{ ...strategy, yaml_content: null }} />)
  for (const name of ['Equity Curve', 'Exit Reasons', 'Estrategia YAML']) {
    expect(screen.getByRole('region', { name })).toHaveTextContent('Sin datos · requiere backend')
  }
})

it('does not label an explicitly non-screening result as Cribado', () => {
  render(<DetailPanel strategy={{ ...strategy, result_class: 'VALIDATED' }} />)
  expect(screen.getByText('VALIDATED')).toBeInTheDocument()
  expect(screen.queryByText('VALIDATED indica un Replay fresco acotado; no implica aprobación ni rentabilidad.')).not.toBeInTheDocument()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: VALIDATED' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent('VALIDATED indica un Replay fresco acotado; no implica aprobación ni rentabilidad.')
  expect(screen.queryByText('Cribado aprox.')).not.toBeInTheDocument()
})

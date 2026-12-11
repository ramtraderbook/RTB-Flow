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
  const screening = screen.getByRole('region', { name: 'Métricas' })
  expect(screening).toHaveTextContent('aprox. (Cribado)')
  expect(screening).toHaveTextContent('no constituyen aprobación financiera')
  expect(screening).not.toHaveTextContent('Cribado (aproximado)')
  expect(within(screening).getByText('1,25')).toBeInTheDocument()
  expect(screen.getByRole('region', { name: 'Curva de equity' })).toHaveTextContent('aprox. (Cribado)')
  expect(screen.getByRole('button', { name: 'Ver operaciones' })).toBeInTheDocument()
  for (const name of ['Copiar', 'Descargar YAML', 'Save en Prod', 'Cerrar']) expect(screen.getByRole('button', { name, exact: true })).toBeInTheDocument()
  expect(screen.queryByRole('region', { name: 'Replay Nautilus (fresco)' })).not.toBeInTheDocument()
  fireEvent.click(back)
  expect(onClose).toHaveBeenCalledOnce()
})

it('keeps fresh Replay evidence separate from approximate metrics', () => {
  const replay_approval = { verdict: 'REJECTED', checks: [{ filter: 'min_pf', observed: 0.7, required: 1, comparison: '>=', passed: false }] }
  render(<DetailPanel strategy={{ ...strategy, fitness_json: { replay_approval } }} />)
  const screening = screen.getByRole('region', { name: 'Métricas' })
  const replay = screen.getByRole('region', { name: 'Replay Nautilus (fresco)' })
  expect(within(replay).getByTestId('replay-approval')).toHaveTextContent('RECHAZADA')
  expect(replay).toHaveTextContent('0,70')
  expect(screening).not.toHaveTextContent('0,70')
})

it('does not label an explicitly non-screening result as Cribado', () => {
  render(<DetailPanel strategy={{ ...strategy, result_class: 'VALIDATED' }} />)
  expect(screen.getByText('VALIDATED')).toBeInTheDocument()
  expect(screen.queryByText('Cribado aprox.')).not.toBeInTheDocument()
})

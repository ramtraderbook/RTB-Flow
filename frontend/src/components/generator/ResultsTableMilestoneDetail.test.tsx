import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import ResultsTable from './ResultsTable'
import AutoResults from './results/AutoResults'
import { projectMilestoneResults, useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
const detail = { id: 42, run_id: 'run_1', strategy_name: 'Alpha', yaml_content: 'name: Alpha', fitness_json: {} }
const ok = (data: unknown) => ({ ok: true, status: 200, json: async () => data }) as Response
const row = { rank: 1, strategy_id: 42, strategy_name: 'Alpha', result_class: 'SCREENING', profit_factor: 1.4, total_trades: 12 }

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ok(url === '/api/generator/strategies/42' ? detail : [])))
})
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

function renderAs(runType: string) {
  const results = runType === 'milestone' ? projectMilestoneResults([row]) : [{ ...row, id: 42 }]
  useGeneratorStore.setState({ ...initial, runType, runId: 'run_1', selectedRunId: 'run_1', status: 'completed',
    results, allResults: results, showAllResults: true }, true)
  return render(<ResultsTable />)
}

it('gives each milestone candidate a Detalle action with full-Replay validation and Save', async () => {
  renderAs('milestone')
  fireEvent.click(screen.getByRole('button', { name: 'Detalle de Alpha' }))
  expect(await screen.findByRole('button', { name: 'Validar con Replay completo' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Guardar estrategia' })).toBeInTheDocument()
  expect(fetch).toHaveBeenCalledWith('/api/generator/strategies/42')
  // The old unguarded milestone buttons stay hidden.
  expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()
  expect(screen.queryByText('Validate fresh')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Detalle de Alpha' }))
  expect(screen.queryByRole('button', { name: 'Validar con Replay completo' })).not.toBeInTheDocument()
})

it('rejects foreign-run detail without exposing its content or actions or sending mutations', async () => {
  const fetcher = vi.fn(async (url: string, _init?: RequestInit) => ok(url === '/api/generator/strategies/42'
    ? { ...detail, run_id: 'foreign-run', strategy_name: 'Foreign strategy', yaml_content: 'foreign-secret-content' }
    : []))
  vi.stubGlobal('fetch', fetcher)
  renderAs('milestone')
  fireEvent.click(screen.getByRole('button', { name: 'Detalle de Alpha' }))
  expect(await screen.findByText('Detalle de estrategia no disponible para esta corrida.')).toBeInTheDocument()
  expect(screen.queryByText('Foreign strategy')).not.toBeInTheDocument()
  expect(screen.queryByText('foreign-secret-content')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /guardar estrategia|validar con replay completo|descargar yaml|ver operaciones/i })).not.toBeInTheDocument()
  expect(fetcher).toHaveBeenCalledWith('/api/generator/strategies/42')
  expect(fetcher.mock.calls.every(([, init]) => !init?.method || init.method.toUpperCase() === 'GET')).toBe(true)
})

it('composes the AUTO summary above its existing strategies table', () => {
  const results = [{ ...row, id: 42 }]
  useGeneratorStore.setState({ ...initial, runType: 'auto', runId: 'run_1', status: 'completed', progress: { tested: 6, total_strategies: 8, passed: 1 }, results, allResults: results, showAllResults: true }, true)
  const view = render(<AutoResults />)
  expect(screen.getByText('Corrida AUTO finalizada')).toBeInTheDocument()
  expect(screen.getByText('6 / 8')).toBeInTheDocument()
  expect(view.container.querySelector('.gen-auto-results-table table')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument()
})

it('shows a preview panel for AUTO and loads the selected strategy', async () => {
  renderAs('auto')
  expect(screen.getByRole('complementary', { name: 'Vista previa de estrategia' })).toBeInTheDocument()
  fireEvent.click(screen.getByText('Alpha'))
  expect(await screen.findByText('name: Alpha')).toBeInTheDocument()
})

it('keeps the previous actions for a non-milestone run', () => {
  renderAs('auto')
  expect(screen.queryByRole('button', { name: 'Detalle de Alpha' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument()
  expect(screen.getByText('Validate fresh')).toBeInTheDocument()
})

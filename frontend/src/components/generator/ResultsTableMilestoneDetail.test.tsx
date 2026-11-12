import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import ResultsTable from './ResultsTable'
import { projectMilestoneResults, useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
const detail = { id: 42, run_id: 'owning-run', strategy_name: 'Alpha', yaml_content: 'name: Alpha', fitness_json: {} }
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

it('keeps the previous actions for a non-milestone run', () => {
  renderAs('auto')
  expect(screen.queryByRole('button', { name: 'Detalle de Alpha' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument()
  expect(screen.getByText('Validate fresh')).toBeInTheDocument()
})

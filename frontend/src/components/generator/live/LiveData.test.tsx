import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import GeneratorPage from '../../../pages/GeneratorPage'
import { MemoryRouter } from 'react-router-dom'
import LLMResultsPanel from '../LLMResultsPanel'
import LiveKpis from './LiveKpis'
import { useGeneratorStore } from '../../../hooks/useGenerator'

it('shows received run identity and bounded progress without inventing missing limits', () => {
  const props = { iterations: [], count: 2, passed: 1, max: 8, cost: 1, elapsed: 20, runId: 'run-1', lane: 'Classic', model: 'modelo', target: 4, budget: 5, window: '2026-01-01 → 2026-02-01' }
  const { rerender } = render(<LiveKpis {...props} />)
  expect(screen.getByText('run-1')).toBeInTheDocument()
  expect(screen.getByText('2026-01-01 → 2026-02-01')).toBeInTheDocument()
  expect(screen.getByText('25,0%')).toBeInTheDocument()
  expect(screen.getByText('20,0%')).toBeInTheDocument()
  expect(screen.getByRole('progressbar', { name: 'Iteraciones' })).toHaveAttribute('aria-valuenow', '25')
  rerender(<LiveKpis {...props} max={null} budget={null} window={null} />)
  expect(screen.queryByText('25,0%')).not.toBeInTheDocument()
  expect(screen.getAllByText('Sin datos').length).toBeGreaterThan(0)
})

it('honors authoritative totals and falls back only when the total is missing', () => {
  const props = { iterations: [{ id: 1, cost_usd: 0.25 }, { id: 2, cost_usd: 0.5 }], count: 2, passed: 1, max: 5, elapsed: 0 }
  const { rerender } = render(<LiveKpis {...props} cost={null} />)
  expect(screen.queryByText('0,750 USD')).not.toBeInTheDocument()
  expect(screen.getByText('—')).toBeInTheDocument()
  rerender(<LiveKpis {...props} />)
  expect(screen.getByText('0,750 USD')).toBeInTheDocument()
  rerender(<LiveKpis {...props} cost={0} />)
  expect(screen.getByText('0,000 USD')).toBeInTheDocument()
  rerender(<LiveKpis {...props} cost={1.25} />)
  expect(screen.getByText('1,250 USD')).toBeInTheDocument()
})

it('does not sum incomplete iteration evidence when the total is missing', () => {
  render(<LiveKpis iterations={[{ id: 1, cost_usd: 0.25 }, { id: 2, cost_usd: null }]} count={2} passed={1} max={5} elapsed={0} />)
  expect(screen.getByTitle('costo incompleto: hay iteraciones sin precio')).toHaveTextContent('—')
  expect(screen.queryByText('0,250 USD')).not.toBeInTheDocument()
})

it('treats the serialized top-level unpriced repair timeout as incomplete', () => {
  const props = { iterations: [{ id: 1, cost_usd: 0.75, unpriced_repair_timeouts: 1, niche: null, catalog_coverage: null, niche_coverage: null, novelty: null }], count: 1, passed: 0, max: 5, elapsed: 0 }
  const { rerender } = render(<LiveKpis {...props} />)
  expect(screen.getByTitle('costo incompleto: hay iteraciones sin precio')).toHaveTextContent('—')
  expect(screen.queryByText('0,750 USD')).not.toBeInTheDocument()
  rerender(<LiveKpis {...props} cost={0.75} />)
  expect(screen.getByTitle('costo incompleto: hay iteraciones sin precio')).toHaveTextContent('—')
})

it('retains the legacy audit timeout fallback', () => {
  render(<LiveKpis iterations={[{ id: 1, cost_usd: 0, llm_audit_json: '{"unpriced_repair_timeouts":1}' }]} count={1} passed={0} max={5} elapsed={0} />)
  expect(screen.getByTitle('costo incompleto: hay iteraciones sin precio')).toHaveTextContent('—')
})

const initial = useGeneratorStore.getState()
const ok = (data: unknown) => ({ ok: true, status: 200, json: async () => data }) as Response

afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('switches from classic to a completed milestone through history without leaking classic KPIs', async () => {
  const rows = Array.from({ length: 6 }, (_, id) => ({ id, run_id: 'classic', outcome: 'pass', cost_usd: 0.1, unpriced_repair_timeouts: id === 0 ? 1 : 0, llm_model: 'classic-model' }))
  useGeneratorStore.setState({ ...initial, runId: 'classic', runType: 'llm', status: 'completed', llmIterations: rows,
    runHistory: [{ run_id: 'milestone', run_type: 'llm' }], loadStatus: vi.fn(), loadHistory: vi.fn(), loadLLMHistory: vi.fn(), loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (String(url).includes('/milestones/')) return ok({ state: 'VALIDATED', shortlist: [], total_cost_usd: 0.375, max_iterations: 8 })
    if (String(url).endsWith('/funnel')) return ok({ attempts: 3, candidates: 1, stages: [] })
    return ok([])
  }))
  render(<MemoryRouter initialEntries={['/?tab=live']}><GeneratorPage /></MemoryRouter>)
  const kpis = screen.getByRole('region', { name: 'Indicadores de la corrida' })
  expect(within(kpis).getByTitle('costo incompleto: hay iteraciones sin precio')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('tab', { name: /Historial/ }))
  fireEvent.click(screen.getByText('milestone'))
  await waitFor(() => expect(useGeneratorStore.getState().runId).toBe('milestone'))
  fireEvent.click(screen.getByRole('tab', { name: /En vivo/ }))
  expect(await within(kpis).findByText('0,375 USD')).toBeInTheDocument()
  expect(within(kpis).getByText('3 / 8')).toBeInTheDocument()
  expect(within(kpis).getByText('1')).toBeInTheDocument()
  expect(screen.queryByText(/Modelo:.*classic-model/)).not.toBeInTheDocument()
})

it('shows persisted completed milestone data and hides controls', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'm1', runType: 'milestone', status: 'completed',
    llmHistory: [{ run_id: 'm1', created_at: '2026-01-01T00:00:00Z', completed_at: '2026-01-01T00:02:05Z', model: 'model-x', provider: 'zen', max_iterations: 10 }],
    llmIterations: Array.from({ length: 10 }, (_, i) => ({ id: i, outcome: i < 2 ? 'pass' : 'fail_fitness', cost_usd: 0.1 })) }, true)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ok(String(url).includes('/milestones/') ? { state: 'VALIDATED', shortlist: [] } : { attempts: 10, candidates: 2, stages: [] })))
  render(<LLMResultsPanel section="live" milestoneFunnel />)
  const kpis = screen.getByRole('region', { name: 'Indicadores de la corrida' })
  expect(await within(kpis).findByText('10 / 10')).toBeInTheDocument()
  expect(within(kpis).getByText('2')).toBeInTheDocument()
  expect(within(kpis).getByText('no disponible')).toBeInTheDocument()
  expect(within(kpis).getByText('2m 5s')).toBeInTheDocument()
  expect(screen.getByText('Transcurrido: 2m 5s')).toBeInTheDocument()
  expect(within(screen.getByTestId('milestone-stepper-block')).getByText(/Modelo:.*model-x/)).toBeInTheDocument()
  for (const name of ['Pausar', 'Reanudar']) expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Detener' })).toBeDisabled()
})

it('excludes wrong-run classic rows from counts, model and cost', () => {
  useGeneratorStore.setState({ ...initial, runId: 'current', runType: 'llm', status: 'completed',
    llmIterations: [{ id: 1, run_id: 'current', outcome: 'pass', cost_usd: 0.25 }, { id: 2, run_id: 'old', outcome: 'pass', cost_usd: 0.1, unpriced_repair_timeouts: 1, llm_model: 'wrong-model' }],
    loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok([])))
  render(<LLMResultsPanel section="live" />)
  const kpis = screen.getByRole('region', { name: 'Indicadores de la corrida' })
  expect(within(kpis).getByText('1 / —')).toBeInTheDocument()
  expect(within(kpis).getByText('0,250 USD')).toBeInTheDocument()
  expect(screen.queryByText(/Modelo:.*wrong-model/)).not.toBeInTheDocument()
})

it('keeps active classic controls and live KPI values', () => {
  useGeneratorStore.setState({ ...initial, runId: 'a1', runType: 'llm', status: 'generating', activeRunStartTs: Date.now() - 6000,
    llmIterations: [{ id: 1, run_id: 'a1', outcome: 'pass', cost_usd: 0.25, llm_model: 'active-model' }] }, true)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ok(String(url).endsWith('/status') ? { max_iterations: 5 } : [])))
  render(<LLMResultsPanel section="live" />)
  const kpis = screen.getByRole('region', { name: 'Indicadores de la corrida' })
  expect(within(kpis).getByText('1 / —')).toBeInTheDocument()
  expect(within(kpis).getByText('0,250 USD')).toBeInTheDocument()
  expect(screen.getByText(/Modelo:.*active-model/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Pausar' })).toBeEnabled()
  expect(screen.queryByRole('button', { name: 'Reanudar' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Detener' })).toBeEnabled()
})

import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import LLMResultsPanel from './LLMResultsPanel'
import ResultsTable from './ResultsTable'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
const ok = (data: unknown) => ({ ok: true, status: 200, json: async () => data }) as Response

afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('lists all eligible iterations independently of top five and financial scores', async () => {
  const iterations = Array.from({ length: 6 }, (_, index) => ({ id: index + 1, run_id: 'classic-1', iteration: index + 1, strategy_id: index + 101, passes_filters: 1, outcome: 'pass', strategy_name: `Candidate ${index + 1}`, profit_factor: index, fitness_score: index }))
  useGeneratorStore.setState({ ...initial, runId: 'classic-1', runType: 'llm', status: 'completed', llmIterations: [...iterations, { id: 10, run_id: 'other', iteration: 0, strategy_id: 999, passes_filters: 1, outcome: 'pass', strategy_name: 'Other run' }, { id: 11, run_id: 'classic-1', iteration: 7, strategy_id: null, passes_filters: 0, outcome: 'rejected', strategy_name: 'Draft' }], llmTopResults: iterations.slice(1).reverse(), loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok([])))
  render(<LLMResultsPanel section="results" />)
  const names = () => within(screen.getByRole('table', { name: 'Estrategias' })).getAllByRole('row').slice(1).map(row => row.textContent)
  expect(names()).toEqual(iterations.map(row => expect.stringContaining(row.strategy_name)))
  expect(screen.queryByText('Other run')).not.toBeInTheDocument()
  expect(screen.queryByText('Draft')).not.toBeInTheDocument()
  useGeneratorStore.setState({ llmIterations: iterations.map(row => ({ ...row, fitness_score: 100 - row.fitness_score, profit_factor: 100 - row.profit_factor })) })
  await waitFor(() => expect(names()).toEqual(iterations.map(row => expect.stringContaining(row.strategy_name))))
})

it('discloses six unlinked classic iterations even when top returns five saved candidates', async () => {
  const iterations = Array.from({ length: 6 }, (_, id) => ({ id, run_id: 'legacy', outcome: 'pass', passes_filters: 1, strategy_id: null }))
  const top = Array.from({ length: 5 }, (_, id) => ({ strategy_id: id + 1, strategy_name: `Top ${id + 1}` }))
  useGeneratorStore.setState({ ...initial, runId: 'legacy', runType: 'llm', status: 'completed' }, true)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (String(url).includes('/iterations')) return ok(iterations)
    if (String(url).includes('/top')) return ok(top)
    if (String(url).includes('/runs/legacy/strategies')) return { ok: false, status: 404 } as Response
    return ok({})
  }))
  render(<LLMResultsPanel section="results" />)
  expect(await screen.findByText(/Vínculo de iteraciones a estrategias no disponible/)).toBeInTheDocument()
  expect(screen.getByText(/cantidad de candidatas no disponible/)).toBeInTheDocument()
  expect(screen.queryByText('Sin candidatas de Cribado aún.')).not.toBeInTheDocument()
  expect(screen.queryByText('Top 1')).not.toBeInTheDocument()
  expect(screen.getByLabelText('ID de estrategia')).toBeInTheDocument()
})

it('keeps same-run milestone actions in ResultsTable', async () => {
  const row = { id: 42, rank: 1, strategy_id: 42, strategy_name: 'Alpha', result_class: 'SCREENING', passes_filters: 1 }
  useGeneratorStore.setState({ ...initial, runType: 'milestone', runId: 'run_1', selectedRunId: 'run_1', results: [row], allResults: [row], showAllResults: true }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({ id: 42, run_id: 'run_1', strategy_name: 'Alpha', fitness_json: {} })))
  render(<ResultsTable />)
  fireEvent.click(screen.getByRole('button', { name: 'Detalle de Alpha' }))
  expect(await screen.findByRole('button', { name: 'Validar con Replay completo' })).toBeEnabled()
  expect(screen.getByRole('button', { name: 'Guardar estrategia' })).toBeEnabled()
})

it('keeps an orphaned historical milestone stopped', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'old', runType: 'milestone', status: 'stopped' }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({ state: 'GENERATING', shortlist: [] })))
  render(<LLMResultsPanel />)
  await waitFor(() => expect(fetch).toHaveBeenCalled())
  await waitFor(() => expect(useGeneratorStore.getState().status).toBe('stopped'))
})

it('shows backend milestone windows in live and results', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'milestone-1', runType: 'milestone', status: 'completed' }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({ state: 'VALIDATED', shortlist: [],
    design_window: { from: '2026-09-02', to: '2026-10-05' },
    holdout_window: { from: '2026-10-06', to: '2026-10-12' } })))
  render(<LLMResultsPanel />)
  const header = await screen.findByTestId('milestone-stepper-block')
  expect(await within(header).findByText('Diseño / Cribado: 2026-09-02 → 2026-10-05')).toBeVisible()
  expect(within(header).getByText('Holdout / Replay: 2026-10-06 → 2026-10-12')).toBeVisible()
  const summary = screen.getByRole('region', { name: 'Resumen de la corrida' })
  expect(within(summary).getByText('Diseño / Cribado: 2026-09-02 → 2026-10-05')).toBeVisible()
  expect(within(summary).getByText('Holdout / Replay: 2026-10-06 → 2026-10-12')).toBeVisible()
})

it('does not place legacy 0/? counters beside a completed classic 10/10', async () => {
  const iterations = Array.from({ length: 10 }, (_, index) => ({
    id: index + 1, run_id: 'classic-1', iteration: index + 1, outcome: index < 3 ? 'pass' : 'fail_fitness',
    passes_filters: index < 3 ? 1 : 0, cost_usd: 0.1, strategy_name: `Candidata ${index + 1}`,
  }))
  useGeneratorStore.setState({ ...initial, runId: 'classic-1', runType: 'llm', status: 'completed', progress: null,
    llmIterations: [...iterations, { id: 99, run_id: 'otra', iteration: 1, outcome: 'pass', strategy_name: 'Corrida ajena', cost_usd: 9 }],
    llmHistory: [{ run_id: 'classic-1', created_at: '2026-01-01T00:00:00Z', completed_at: '2026-01-01T00:02:05Z', max_iterations: 10, total_tested: 10, passed_count: 3 }],
    loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const path = String(url)
    if (path.endsWith('/status')) return ok({ status: 'completed', max_iterations: 10, total_tested: 10, passed_count: 3 })
    if (path.includes('/iterations')) return ok([...iterations, { id: 99, run_id: 'otra', iteration: 1, outcome: 'pass', strategy_name: 'Corrida ajena', cost_usd: 9 }])
    return ok([])
  }))
  render(<LLMResultsPanel section="live" />)
  const kpis = screen.getByRole('region', { name: 'Indicadores de la corrida' })
  expect(within(kpis).getByText('10 / 10')).toBeInTheDocument()
  expect(document.body.textContent).not.toContain('0/?')
  expect(screen.queryByText('ITERS')).not.toBeInTheDocument()
  expect(screen.queryByText(/Run LLM en curso/)).not.toBeInTheDocument()
  expect(screen.queryByText(/Run LLM completado — 0 estrategias pasaron/)).not.toBeInTheDocument()
  expect(await screen.findByText('Candidata 1')).toBeInTheDocument()
  expect(screen.queryByText('Corrida ajena')).not.toBeInTheDocument()
  expect(screen.queryByText('Sin iteraciones aun')).not.toBeInTheDocument()
  expect(screen.getByText('COMPLETADO')).toBeInTheDocument()
  expect(screen.getByText('Transcurrido: 2m 5s')).toBeInTheDocument()
  for (const name of ['Pausar', 'Reanudar', 'Detener']) expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
})

it('keeps the run start when a milestone payload carries a different created_at', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'milestone-1', runType: 'milestone', status: 'completed',
    llmHistory: [{ run_id: 'milestone-1', created_at: '2026-01-01T00:00:00Z', completed_at: '2026-01-01T00:02:05Z', max_iterations: 10 }],
    loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ok(String(url).includes('/milestones/')
    ? { state: 'COMPLETED_NO_VALIDATED_CANDIDATE', terminal_reason: 'empty_shortlist', shortlist: [], created_at: '2026-01-01T00:02:00Z', attempts: [] }
    : { attempts: 10, candidates: 0, stages: [] })))
  render(<LLMResultsPanel section="live" milestoneFunnel />)
  expect(await screen.findByText(/sin candidatas en la lista corta/)).toBeInTheDocument()
  expect(screen.getByText('Transcurrido: 2m 5s')).toBeInTheDocument()
  const kpis = screen.getByRole('region', { name: 'Indicadores de la corrida' })
  expect(within(kpis).getByText('2m 5s')).toBeInTheDocument()
  expect(screen.queryByText('Transcurrido: 5s')).not.toBeInTheDocument()
  expect(screen.queryByText('Sin iteraciones aun')).not.toBeInTheDocument()
  expect(screen.getByText(/no lista filas de iteraciones clásicas/)).toBeInTheDocument()
  expect(screen.getByText(/informa 10 iteraciones/)).toBeInTheDocument()
})

it('keeps classic live progress and screening filter readable at 12px', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'classic-1', runType: 'llm', status: 'completed', llmIterations: [], loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({})))
  render(<LLMResultsPanel section="live" />)
  expect(await screen.findByText(/Objetivo:/)).toHaveStyle({ color: '#A7B3D0', fontSize: '12px' })
  expect(screen.getByText(/Iteraciones:/)).toHaveStyle({ color: '#A7B3D0', fontSize: '12px' })
  const activity = screen.getByText('Actividad:').parentElement as HTMLElement
  expect(screen.getByText('Actividad:')).toHaveStyle({ color: '#A7B3D0', fontSize: '12px' })
  expect(within(activity).getByText('—')).toHaveStyle({ color: '#A7B3D0' })
  expect(screen.getByText('Solo candidatas de Cribado')).toHaveStyle({ color: '#A7B3D0', fontSize: '12px' })
})

it('shows and toggles classic iteration detail on the results tab', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'classic-1', runType: 'llm', status: 'completed',
    llmIterations: [{ id: 1, run_id: 'classic-1', iteration: 3, strategy_id: 11, passes_filters: 1, outcome: 'pass', strategy_name: 'Estrategia prueba' }],
    loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ok(String(url).endsWith('/status') ? {} : [])))
  render(<LLMResultsPanel section="results" />)
  await waitFor(() => expect(fetch).toHaveBeenCalled())
  const button = screen.getByRole('button', { name: 'Ver detalle de Estrategia prueba' })
  fireEvent.click(button)
  const detail = await screen.findByRole('region', { name: 'Detalle de iteración' })
  expect(within(detail).getByText('ITER #3 | — | —')).toBeVisible()
  fireEvent.click(button)
  expect(screen.queryByRole('region', { name: 'Detalle de iteración' })).not.toBeInTheDocument()
})

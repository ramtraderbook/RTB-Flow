import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import LLMResultsPanel from './LLMResultsPanel'
import ResultsTable from './ResultsTable'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
const ok = (data: unknown) => ({ ok: true, status: 200, json: async () => data }) as Response

afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('hides live controls for a failed run', () => {
  useGeneratorStore.setState({ ...initial, runId: 'old', runType: 'llm', status: 'error', loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok([])))
  render(<LLMResultsPanel section="live" />)
  const strip = screen.getByRole('region', { name: 'Estado de la corrida' })
  expect(within(strip).queryByRole('button', { name: 'Detener' })).not.toBeInTheDocument()
  expect(within(strip).queryByRole('button', { name: 'Pausar' })).not.toBeInTheDocument()
})

it('lists all eligible iterations independently of top five and financial scores', async () => {
  const iterations = Array.from({ length: 6 }, (_, index) => ({ id: index + 1, run_id: 'classic-1', iteration: index + 1, strategy_id: index + 101, passes_filters: 1, outcome: 'pass', strategy_name: `Candidate ${index + 1}`, profit_factor: index, fitness_score: index }))
  useGeneratorStore.setState({ ...initial, runId: 'classic-1', runType: 'llm', status: 'completed', llmIterations: [...iterations, { id: 10, run_id: 'other', iteration: 0, strategy_id: 999, passes_filters: 1, outcome: 'pass', strategy_name: 'Other run' }, { id: 11, run_id: 'classic-1', iteration: 7, strategy_id: null, passes_filters: 0, outcome: 'rejected', strategy_name: 'Draft' }], llmTopResults: iterations.slice(1).reverse(), loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok([])))
  render(<LLMResultsPanel section="results" />)
  const names = () => within(screen.getByRole('table', { name: 'Estrategias' })).getAllByRole('row').slice(2).map(row => row.textContent)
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

it('offers a results workspace with a searchable candidate list and iterations tab', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'classic-1', runType: 'llm', status: 'completed', llmIterations: [{ id: 1, run_id: 'classic-1', iteration: 1, strategy_id: 11, passes_filters: 1, outcome: 'pass', strategy_name: 'Alpha' }], loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({})))
  render(<LLMResultsPanel section="results" />)
  expect(screen.getByRole('region', { name: 'Embudo de resultados' })).toBeVisible()
  expect(screen.getByRole('heading', { name: /Estrategias/, level: 2 })).toBeVisible()
  fireEvent.change(screen.getByLabelText('Buscar'), { target: { value: 'zzz' } })
  expect(screen.getByText('Sin estrategias para estos filtros.')).toBeVisible()
  fireEvent.click(screen.getByRole('tab', { name: 'Iteraciones' }))
  expect(screen.getByRole('region', { name: 'Iteraciones de resultados' })).toBeVisible()
})

it('expone la explicación de iteraciones milestone en resultados', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'milestone-result', runType: 'milestone', status: 'completed' }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({ state: 'VALIDATED', shortlist: [] })))
  render(<LLMResultsPanel section="results" />)
  fireEvent.click(screen.getByRole('tab', { name: 'Iteraciones' }))
  const full = 'Este carril no lista iteraciones clásicas.'
  expect(screen.queryByText(full)).not.toBeInTheDocument()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Iteraciones clásicas en resultados' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent(full)
  await waitFor(() => expect(fetch).toHaveBeenCalled())
})

it('shows the quality report and niche archive together for the quality board', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'classic-q', runType: 'llm', status: 'completed', loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({})))
  render(<LLMResultsPanel section="quality" />)
  expect(screen.getByRole('region', { name: 'Tablero de calidad' })).toBeVisible()
  expect(screen.getByRole('region', { name: 'Mapa de nichos' })).toBeVisible()
})

it('keeps an orphaned historical milestone stopped', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'old', runType: 'milestone', status: 'stopped' }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({ state: 'GENERATING', shortlist: [] })))
  render(<LLMResultsPanel />)
  await waitFor(() => expect(fetch).toHaveBeenCalled())
  await waitFor(() => expect(useGeneratorStore.getState().status).toBe('stopped'))
})

it.each([['GENERATING', 'Detenida'], ['VALIDATED', 'Validada'], ['FUTURE_STATE', 'Desconocido']])('labels milestone state %s in the results summary', async (state, label) => {
  useGeneratorStore.setState({ ...initial, runId: 'milestone-label', runType: 'milestone', status: 'completed' }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({ state, shortlist: [] })))
  render(<LLMResultsPanel section="results" />)
  const summary = screen.getByRole('region', { name: 'Resumen de la corrida' })
  expect(await within(summary).findByText(label)).toBeVisible()
})

it('shows unfinished validation consistently for a completed inactive milestone', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'old-validation', runType: 'milestone', status: 'stopped', llmHistory: [{ run_id: 'old-validation', status: 'completed', milestone_state: 'VALIDATING' }] }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({ state: 'VALIDATING', shortlist: [] })))
  render(<LLMResultsPanel />)
  await waitFor(() => expect(screen.getByRole('region', { name: 'Estado de la corrida' })).toHaveTextContent('Validación sin terminar'))
  expect(screen.getByTestId('milestone-stepper-block')).toHaveTextContent('Actividad · fase actual: Validación sin terminar')
  expect(within(screen.getByRole('region', { name: 'Resumen de la corrida' })).getByText('Validación sin terminar')).toBeVisible()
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
  expect(within(summary).getByText('2026-09-02 → 2026-10-05')).toBeVisible()
  expect(within(summary).getByText('2026-10-06 → 2026-10-12')).toBeVisible()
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


it('blocks rejected AUTO preview save', async () => {
  const row = { id: 42, strategy_name: 'Rejected', replay_approval: { verdict: 'REJECTED' } }
  useGeneratorStore.setState({ ...initial, runType: 'auto', runId: 'r', selectedRunId: 'r', expandedId: 42, results: [row], allResults: [row] }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({ ...row, yaml_content: 'name: test' })))
  render(<ResultsTable />)
  expect(await screen.findByRole('button', { name: 'Save en Prod' })).toBeDisabled()
})


it('uses a level-two heading for live activity', () => {
  useGeneratorStore.setState({ ...initial, runId: 'live-heading', runType: 'milestone', status: 'completed' }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({ state: 'VALIDATED', shortlist: [] })))
  render(<LLMResultsPanel section="live" />)
  expect(screen.getByRole('heading', { name: 'Actividad reciente', level: 2 })).toBeVisible()
})

it('shows classic backend error and scrollable iterations', () => {
  useGeneratorStore.setState({ ...initial, runId: 'classic', runType: 'llm', status: 'error', progress: { error_message: 'backend failure' }, loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ok({})))
  render(<LLMResultsPanel />)
  expect(within(screen.getByRole('region', { name: 'Telemetría classic' })).getByText('backend failure')).toBeVisible()
  fireEvent.click(screen.getByRole('tab', { name: 'Iteraciones' }))
  expect(screen.getByRole('region', { name: 'Iteraciones de resultados' })).toHaveAttribute('tabindex', '0')
})

import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import LLMResultsPanel from '../LLMResultsPanel'
import ProgressPanel from '../ProgressPanel'
import GeneratorPage from '../../../pages/GeneratorPage'
import { MemoryRouter } from 'react-router-dom'
import { useGeneratorStore } from '../../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
const ok = (data: unknown) => ({ ok: true, status: 200, json: async () => data }) as Response
const setup = (runType: string, status: string) => {
  useGeneratorStore.setState({ ...initial, runId: 'live-1', runType, status, llmIterations: [], llmTopResults: [],
    pauseRun: vi.fn(), resumeRun: vi.fn(), stopRun: vi.fn() }, true)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ok(String(url).includes('/milestones/')
    ? { state: 'COMPLETED_NO_VALIDATED_CANDIDATE', terminal_reason: 'empty_shortlist', shortlist: [] }
    : String(url).endsWith('/funnel') ? { stages: [], candidates: 0 } : String(url).endsWith('/status') ? { status, max_iterations: 10 } : [])))
}
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it.each([
  ['llm', 'generating', false, true, false],
  ['llm', 'paused', true, false, false],
  ['auto', 'generating', true, true, false],
  ['milestone', 'generating', true, true, false],
])('preserves %s %s control availability', (type, status, pause, resume, stop) => {
  setup(type, status)
  render(<ProgressPanel />)
  expect(screen.getByRole('button', { name: 'Pausar' }).hasAttribute('disabled')).toBe(pause)
  expect(screen.getByRole('button', { name: 'Reanudar' }).hasAttribute('disabled')).toBe(resume)
  expect(screen.getByRole('button', { name: 'Detener' }).hasAttribute('disabled')).toBe(stop)
})

it('keeps AUTO counters and controls without the classic LLM legacy line', () => {
  useGeneratorStore.setState({ ...initial, runId: 'auto-1', runType: 'auto', status: 'generating', progress: { total_strategies: 8, tested: 3, passed: 1, failed: 2, elapsed_seconds: 12 } }, true)
  render(<ProgressPanel />)
  expect(screen.getByText('GENERADAS')).toBeInTheDocument()
  expect(screen.getByText('3/8 estrategias')).toBeInTheDocument()
  expect(screen.getByText('Transcurrido: 12s')).toBeInTheDocument()
  expect(screen.queryByText(/Run LLM en curso/)).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Detener' })).toBeEnabled()
  expect(screen.getByRole('button', { name: 'Pausar' })).toBeDisabled()
})

it('hides controls for a terminal run', () => {
  setup('llm', 'completed')
  render(<ProgressPanel />)
  for (const name of ['Pausar', 'Reanudar', 'Detener']) expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
})

it('loads milestone KPIs through the page without classic endpoints', async () => {
  useGeneratorStore.setState({ ...initial, runId: null, runType: null, status: 'idle', llmIterations: [], llmHistory: [] }, true)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const path = String(url)
    if (path.endsWith('/llm/runs/active')) return ok({ active: false, run_id: 'llm_m1', run_type: 'milestone', milestone_state: 'COMPLETED_NO_VALIDATED_CANDIDATE' })
    if (path.endsWith('/llm/milestones/llm_m1')) return ok({ state: 'COMPLETED_NO_VALIDATED_CANDIDATE', shortlist: [] })
    if (path.endsWith('/llm/runs/llm_m1/funnel')) return ok({ attempts: 7, candidates: 2, in_progress: 0, skipped: 0, unclassified: 0, stages: [] })
    return ok([])
  }))
  render(<MemoryRouter initialEntries={['/?tab=live']}><GeneratorPage /></MemoryRouter>)
  const kpis = await screen.findByRole('region', { name: 'Indicadores de la corrida' })
  expect(await within(kpis).findByText('7 / —')).toHaveAttribute('title', 'no informado por la API')
  expect(within(kpis).getByText('2')).toBeInTheDocument()
  expect(within(kpis).getByText('no disponible')).toHaveAttribute('title')
  expect(within(screen.getByTestId('milestone-stepper-block')).getByText('no disponible')).toHaveAttribute('title')
  const urls = vi.mocked(fetch).mock.calls.map(([url]) => String(url))
  expect(urls).toContain('/api/generator/llm/runs/llm_m1/funnel')
  expect(urls.some(url => /\/llm\/runs\/llm_m1\/(iterations|status|top)/.test(url))).toBe(false)
})

it('shows consistent completed milestone metadata without classic-only zeros', async () => {
  setup('milestone', 'completed')
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const path = String(url)
    if (path.includes('/milestones/')) return ok({ state: 'VALIDATED', shortlist: [], provider: 'zen', model: 'model-x', max_iterations: 10, total_cost_usd: 0.375 })
    if (path.endsWith('/funnel')) return ok({ attempts: 10, candidates: 2, stages: [] })
    return ok([])
  }))
  render(<LLMResultsPanel section="live" milestoneFunnel />)
  expect(await within(screen.getByTestId('milestone-stepper-block')).findByText(/zen \/ model-x/)).toBeInTheDocument()
  expect(screen.queryByRole('region', { name: 'Resumen de la corrida' })).not.toBeInTheDocument()
  const kpis = screen.getByRole('region', { name: 'Indicadores de la corrida' })
  expect(within(kpis).getByText('10 / 10')).toBeInTheDocument()
  expect(within(kpis).getByText('0,375 USD')).toBeInTheDocument()
  expect(screen.queryByText(/Objetivo: 0 candidatas/)).not.toBeInTheDocument()
  expect(screen.queryByText('0/—')).not.toBeInTheDocument()
})

it('invokes the existing pause and stop actions for an active classic run', () => {
  setup('llm', 'generating')
  render(<ProgressPanel />)
  fireEvent.click(screen.getByRole('button', { name: 'Pausar' }))
  fireEvent.click(screen.getByRole('button', { name: 'Detener' }))
  expect(useGeneratorStore.getState().pauseRun).toHaveBeenCalledOnce()
  expect(useGeneratorStore.getState().stopRun).toHaveBeenCalledOnce()
})

it('invokes the existing resume action for a paused classic run', () => {
  setup('llm', 'paused')
  render(<ProgressPanel />)
  fireEvent.click(screen.getByRole('button', { name: 'Reanudar' }))
  expect(useGeneratorStore.getState().resumeRun).toHaveBeenCalledOnce()
})

it('renders each live block in the En vivo tab', async () => {
  setup('milestone', 'completed')
  useGeneratorStore.setState({ loadStatus: vi.fn(), loadHistory: vi.fn(), loadLLMHistory: vi.fn() })
  render(<MemoryRouter initialEntries={['/?tab=live']}><GeneratorPage /></MemoryRouter>)
  expect(await screen.findByText('Rechazada')).toBeInTheDocument()
  for (const name of ['Indicadores de la corrida', 'Embudo de iteraciones', 'Estado y guardas', 'Iteraciones', 'Razonamiento', 'Mapa de nichos']) {
    expect(await screen.findByRole('region', { name })).toBeVisible()
  }
})

it.each(['llm', 'milestone'])('keeps Estado y guardas at heading level 2 on the %s lane', async (runType) => {
  setup(runType, 'completed')
  render(<LLMResultsPanel section="live" milestoneFunnel />)
  const heading = await screen.findByRole('heading', { name: 'Estado y guardas' })
  expect(heading.tagName).toBe('H2')
  expect(heading).toHaveStyle({ fontSize: '14px', lineHeight: '1.3', margin: '0px 0px 4px' })
  expect(screen.getByRole('region', { name: 'Estado y guardas' })).toContainElement(heading)
  expect(screen.getByRole('heading', { name: 'Razonamiento' }).tagName).toBe('H3')
  expect(screen.getByRole('region', { name: 'Razonamiento' })).toBeInTheDocument()
  if (runType === 'milestone') expect(screen.getByText('Las guardas clásicas no están disponibles para este carril.')).toBeInTheDocument()
  else expect(screen.queryByText('Las guardas clásicas no están disponibles para este carril.')).not.toBeInTheDocument()
})

it('composes the live blocks and puts the rejection reason with the stepper', async () => {
  setup('milestone', 'completed')
  render(<LLMResultsPanel section="live" milestoneFunnel />)
  const header = await screen.findByTestId('milestone-stepper-block')
  expect(within(header).getByText('Rechazada')).toHaveClass('loss')
  expect(within(header).getByText(/sin candidatas en la lista corta/)).toBeInTheDocument()
  for (const name of ['Indicadores de la corrida', 'Embudo de iteraciones', 'Estado y guardas', 'Iteraciones', 'Razonamiento', 'Mapa de nichos']) {
    expect(await screen.findByRole('region', { name })).toBeInTheDocument()
  }
})

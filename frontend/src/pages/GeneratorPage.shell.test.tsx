import { expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import GeneratorPage from './GeneratorPage'
import { useGeneratorStore } from '../hooks/useGenerator'

vi.mock('../components/generator/ConfigPanel', () => ({ default: ({ mode }: any) => <div>Config {mode}<button onClick={() => useGeneratorStore.getState().startRun({ mode })}>Lanzar búsqueda AUTO</button></div> }))
vi.mock('../components/generator/ProgressPanel', () => ({ default: () => <div>Progress marker {useGeneratorStore((s) => s.runId)}</div> }))
vi.mock('../components/generator/ResultsTable', () => ({ default: () => <div>Results marker</div> }))
vi.mock('../components/generator/RunHistory', () => ({ default: () => <div>History marker</div> }))
vi.mock('../components/generator/MilestoneFunnel', () => ({ default: () => <div>Milestone marker</div> }))
vi.mock('../components/generator/LLMResultsPanel', () => ({ default: () => <div>LLM marker</div> }))
function Location() { return <output data-testid="location">{useLocation().search}</output> }

it('navigates the Generator tabs and mode with URL and keyboard', () => {
  const { container } = render(<MemoryRouter><GeneratorPage /><Location /></MemoryRouter>)
  expect(container.querySelector('.gen-theme')).toHaveClass('gen-shell-wrapper')
  expect(screen.getAllByRole('tab')).toHaveLength(5)
  expect(screen.getByText('Config llm')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'LLM', pressed: true })).toBeVisible()
  const header = screen.getByRole('heading', { name: 'Generador de estrategias' }).closest('header')!
  expect(header).toContainElement(screen.getByRole('tablist'))
  expect(header).toContainElement(screen.getByRole('button', { name: 'AUTO' }))
  fireEvent.click(screen.getByRole('button', { name: 'AUTO', pressed: false }))
  expect(screen.getByText('Config auto')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'LLM', pressed: false }))
  expect(screen.getByRole('button', { name: 'LLM', pressed: true })).toBeVisible()
  fireEvent.click(screen.getByRole('tab', { name: 'En vivo' }))
  expect(container.querySelector('.gen-theme')).toHaveClass('gen-shell-wrapper')
  expect(screen.getByTestId('location')).toHaveTextContent('tab=live')
  expect(screen.getByText('Progress marker')).toBeVisible()
  fireEvent.keyDown(screen.getByRole('tab', { name: 'En vivo' }), { key: 'ArrowRight' })
  expect(screen.getByTestId('location')).toHaveTextContent('tab=results')
  expect(screen.getByText('Results marker')).toBeVisible()
  fireEvent.click(screen.getByRole('tab', { name: 'Historial y comparación' }))
  expect(screen.getByText('History marker')).toBeVisible()
  fireEvent.click(screen.getByRole('tab', { name: 'Calidad' }))
  expect(screen.getByRole('tabpanel', { name: 'Calidad' })).toBeVisible()
})

it('keeps AUTO selected and shows the launched run despite an inactive failed LLM probe', async () => {
  const previous = useGeneratorStore.getState()
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => String(url).endsWith('/run') ? { run_id: 'gen_new', total_strategies: 10 } : { active: false, run_id: 'llm_old', run_type: 'milestone', milestone_state: 'FAILED' } })))
  useGeneratorStore.setState({ ...previous, runId: null, runType: null, status: 'idle', loadStatus: vi.fn(), loadHistory: vi.fn(), loadLLMHistory: vi.fn() }, true)
  try {
    render(<MemoryRouter><GeneratorPage /></MemoryRouter>)
    fireEvent.click(screen.getByRole('button', { name: 'AUTO' }))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Lanzar búsqueda AUTO' })); await Promise.resolve() })
    await act(async () => { await previous.loadStatus() })
    fireEvent.click(screen.getByRole('tab', { name: 'En vivo' }))
    expect(screen.getByRole('button', { name: 'AUTO', pressed: true })).toBeVisible()
    expect(screen.getByText('Progress marker gen_new')).toBeVisible()
  } finally { vi.unstubAllGlobals(); act(() => useGeneratorStore.setState(previous, true)) }
})

it.each(['live', 'results'])('shows the loaded run type on %s and keeps the launch form mode', (tab) => {
  const previous = useGeneratorStore.getState()
  useGeneratorStore.setState({ runId: 'run-1', runType: 'milestone', loadStatus: vi.fn(), loadHistory: vi.fn(), loadLLMHistory: vi.fn(), loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() })
  try {
    render(<MemoryRouter initialEntries={[`/?tab=${tab}`]}><GeneratorPage /></MemoryRouter>)
    expect(screen.getByRole('button', { name: 'LLM', pressed: true })).toBeVisible()
    act(() => useGeneratorStore.setState({ runType: 'auto' }))
    expect(screen.getByRole('button', { name: 'AUTO', pressed: true })).toBeVisible()
    act(() => useGeneratorStore.setState({ runType: 'llm' }))
    expect(screen.getByRole('button', { name: 'LLM', pressed: true })).toBeVisible()
    fireEvent.click(screen.getByRole('tab', { name: 'Lanzar' }))
    expect(screen.getByRole('button', { name: 'LLM', pressed: true })).toBeVisible()
  } finally {
    act(() => useGeneratorStore.setState(previous, true))
  }
})

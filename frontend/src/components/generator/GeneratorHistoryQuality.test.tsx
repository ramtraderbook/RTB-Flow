import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import GeneratorPage from '../../pages/GeneratorPage'
import NicheArchive from './NicheArchive'
import LLMQualityPanel from './LLMQualityPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

vi.mock('./ConfigPanel', () => ({ default: () => null }))
vi.mock('./ProgressPanel', () => ({ default: () => null }))
vi.mock('./ResultsTable', () => ({ default: () => null }))
vi.mock('./results/AutoResults', () => ({ default: () => null }))
vi.mock('./LLMResultsPanel', () => ({ default: () => <div>Reporte de calidad</div> }))
const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })
const setup = (state: object, tab: string) => {
  useGeneratorStore.setState({ ...initial, loadStatus: vi.fn(), loadHistory: vi.fn(), loadLLMHistory: vi.fn(), loadLLMIterations: vi.fn(), loadLLMTop: vi.fn(), ...state }, true)
  return render(<MemoryRouter initialEntries={[`/?tab=${tab}`]}><GeneratorPage /></MemoryRouter>)
}

it('labels unavailable latency distributions as requiring backend data', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) }))
  render(<LLMQualityPanel runId="run" />)
  fireEvent.click(await screen.findByText('Calidad del generador'))
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Distribución por iteración' }))
  expect(screen.getByText(/p95 y distribución.*Sin datos · requiere backend/)).toBeVisible()
})

it('reports only backend coverage without inventing a matrix coverage percentage', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ coverage_pct: 12.5, cells: [
    { niche: ['momentum', 'scalping', 'trend', 'long', 'fixed'], trials: 3, eligible: 2, representative: null },
    { niche: ['momentum', 'intraday', 'reversal', 'short', 'fixed'], trials: 1, eligible: 0, representative: null },
  ] }) }))
  render(<NicheArchive runId="run" />)
  expect(await screen.findByText('Cobertura del backend: 12,5%')).toBeVisible()
  expect(screen.queryByText(/Cobertura: 50,0%/)).not.toBeInTheDocument()
})

it('shows the history table and its quality action without expanding a legacy toggle', () => {
  setup({ runHistory: [{ run_id: 'auto-1', run_type: 'auto', status: 'completed' }] }, 'history')
  expect(screen.getByRole('heading', { name: /Corridas \(1\)/ })).toBeVisible()
  expect(screen.getByRole('columnheader', { name: 'Run' })).toBeVisible()
  expect(screen.getByRole('button', { name: 'auto-1' })).toBeVisible()
  expect(screen.queryByRole('button', { name: /Historial de Runs/ })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Ver calidad' }))
  expect(screen.getByText('Elegí una corrida LLM en Historial para ver su calidad')).toBeVisible()
})

it('offers history rather than requesting an archive when no LLM run is selected', () => {
  const fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
  setup({ runId: 'stale', selectedRunId: null, runType: 'llm' }, 'quality')
  expect(screen.getByText('Elegí una corrida LLM en Historial para ver su calidad')).toBeVisible()
  expect(fetchMock).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Ir a Historial' }))
  expect(screen.getByRole('heading', { name: /Corridas/ })).toBeVisible()
})

it('explains the milestone quality limitation', () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 404 }))
  setup({ runId: 'milestone', selectedRunId: 'milestone', runType: 'milestone' }, 'quality')
  expect(screen.getByText('Métricas por iteración: solo carril clásico').closest('section')).toHaveClass('llm-quality-notice')
  const cases = [
    ['Ayuda: Calidad de búsqueda', 'Corrida seleccionada: milestone · evidencia descriptiva, no financiera.'],
    ['Ayuda: Carril milestone', 'Las métricas de calidad por iteración se calculan solo para el carril clásico'],
  ]
  for (const [label, full] of cases) {
    expect(screen.queryByText(full)).not.toBeInTheDocument()
    const trigger = screen.getByRole('button', { name: label })
    fireEvent.focus(trigger)
    expect(screen.getByRole('tooltip')).toHaveTextContent(full)
    fireEvent.blur(trigger)
  }
  expect(screen.getByText('Reporte de calidad')).toBeInTheDocument()
  expect(screen.getByText('Reporte de calidad')).not.toBeVisible()
})

it('keeps the selected quality report visible when the archive API fails', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 404 }))
  setup({ runId: 'selected', selectedRunId: 'selected', runType: 'llm' }, 'quality')
  expect(screen.getByText('Reporte de calidad')).toBeVisible()
  expect(await screen.findByText('Mapa de nichos no disponible (la API no respondió)')).toBeVisible()
})

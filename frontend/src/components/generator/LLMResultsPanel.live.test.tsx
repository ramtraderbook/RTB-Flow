import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within, waitFor } from '@testing-library/react'
import LLMResultsPanel from './LLMResultsPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('expone las aclaraciones milestone al enfocar su ayuda', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'live-1', runType: 'milestone', status: 'completed', loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() } as any, true)
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ state: 'VALIDATED', shortlist: [] }) })))
  render(<LLMResultsPanel section="live" />)
  fireEvent.click(screen.getByText('Estado y guardas · mapa de nichos'))
  for (const [label, full] of [
    ['Ayuda: Etapas detalladas', 'Etapas detalladas: Ilustrativo · requiere datos nuevos del backend'],
    ['Ayuda: Iteraciones clásicas', 'Este carril no lista filas de iteraciones clásicas.'],
    ['Ayuda: Guardas clásicas', 'Las guardas clásicas no están disponibles para este carril.'],
    ['Ayuda: Razonamiento por iteración', 'Razonamiento por iteración no disponible para milestone.'],
  ]) {
    expect(screen.queryByText(full)).not.toBeInTheDocument()
    const trigger = screen.getByRole('button', { name: label })
    fireEvent.focus(trigger)
    expect(screen.getByRole('tooltip')).toHaveTextContent(full)
    fireEvent.blur(trigger)
  }
  await waitFor(() => expect(fetch).toHaveBeenCalled())
})

it('shows the same cost as LiveKpis for unpriced repairs and priced rows', async () => {
  const rows = [{ id: 1, run_id: 'live-1', outcome: 'pass', cost_usd: 0.75, unpriced_repair_timeouts: 1 }]
  useGeneratorStore.setState({ ...initial, runId: 'live-1', runType: 'llm', status: 'completed', llmIterations: rows, llmHistory: [{ run_id: 'live-1', total_cost_usd: 0.75 }], loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() } as any, true)
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) })))
  render(<LLMResultsPanel section="live" />)
  const strip = screen.getByRole('region', { name: 'Estado de la corrida' })
  expect(strip).toHaveTextContent('Costo: — / — USD')
  expect(within(screen.getByRole('region', { name: 'Indicadores de la corrida' })).getByTitle('costo incompleto: hay iteraciones sin precio')).toHaveTextContent('—')
  await waitFor(() => expect(fetch).toHaveBeenCalled())
})

it.each([['completed', 'Completada'], ['stopped', 'Detenida'], ['error', 'Fallida']])('shows terminal state instead of an active classic phase: %s', async (status, label) => {
  useGeneratorStore.setState({ ...initial, runId: 'live-1', runType: 'llm', status, progress: { current_strategy: 'stale' }, loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() } as any, true)
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) })))
  render(<LLMResultsPanel section="live" />)
  const track = screen.getByTestId('milestone-stepper-block')
  expect(track).toHaveTextContent(`Actividad · fase actual: ${label}`)
  expect(track.querySelector('.active')).toBeNull()
  await waitFor(() => expect(fetch).toHaveBeenCalled())
})

it.each([['llm', 'generating', 'Pausar'], ['llm', 'paused', 'Reanudar'], ['milestone', 'generating', null]])('composes the live ledger and lane controls for %s / %s', async (runType, status, control) => {
  useGeneratorStore.setState({ ...initial, runId: 'live-1', runType, status, loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() } as any, true)
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ state: 'GENERATING', shortlist: [] }) })))
  render(<LLMResultsPanel section="live" />)
  const strip = screen.getByRole('region', { name: 'Estado de la corrida' })
  expect(within(strip).getByRole('button', { name: 'Detener' })).toBeVisible()
  if (control) expect(within(strip).getByRole('button', { name: control })).toBeVisible()
  else expect(within(strip).queryByRole('button', { name: /Pausar|Reanudar/ })).not.toBeInTheDocument()
  expect(screen.getByRole('region', { name: 'Iteraciones' })).toBeVisible()
  expect(screen.getByRole('region', { name: 'Actividad reciente' })).toHaveTextContent('requiere datos nuevos del backend')
})

import { afterEach, expect, it, vi } from 'vitest'
import { render, screen, within, waitFor } from '@testing-library/react'
import LLMResultsPanel from './LLMResultsPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it.each([['completed', 'Completada'], ['stopped', 'Detenida'], ['error', 'Error']])('shows terminal state instead of an active classic phase: %s', async (status, label) => {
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

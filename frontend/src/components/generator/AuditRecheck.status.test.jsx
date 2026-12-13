import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import LLMResultsPanel from './LLMResultsPanel'
import RunHistory from './RunHistory'
import { useGeneratorStore as store } from '../../hooks/useGenerator'
import { clearCapabilitiesCache } from '../../utils/runCapabilities'

const initial = store.getState()
const ok = data => ({ ok: true, status: 200, json: async () => data })
afterEach(() => { cleanup(); clearCapabilitiesCache(); vi.unstubAllGlobals(); store.setState(initial, true); localStorage.clear() })

it.each([
  ['classic completed after idle', 'completed', null, false, 'Completada'],
  ['inactive orphan classic', 'in_progress', null, false, 'Detenida'],
  ['inactive orphan milestone', 'in_progress', 'VALIDATING', false, 'Validación sin terminar'],
  ['original inactive milestone', 'completed', 'VALIDATING', false, 'Validación sin terminar'],
  ['active classic', 'in_progress', null, true, 'Generando'],
  ['unknown terminal reason', 'failed', 'FAILED', false, 'Fallida', 'FUTURE_REASON'],
])('S2: %s has a consistent Spanish status', async (name, status, state, active, expected, reason) => {
  const id = 'llm_probe'
  const historyRow = { run_id: id, run_type: 'llm', lane: state ? 'milestone' : 'classic', status, milestone_state: state, terminal_reason: reason }
  const idle = name === 'classic completed after idle'
  const fetchMock = vi.fn(async path => {
    if (path.endsWith('/llm/runs/active')) return ok(idle ? { active: false, run_id: null, status: null } : { active, run_id: id, status: state ?? status, run_type: state ? 'milestone' : 'llm', milestone_state: state })
    if (path === '/api/generator/status') return ok({ status: 'idle' })
    if (path.endsWith('/runs?limit=20')) return ok([historyRow])
    if (path.endsWith('/capabilities')) return ok({ milestone: Boolean(state), quality_dashboard: false })
    if (path.endsWith('/milestones/'+id)) return ok({ state, terminal_reason: reason, shortlist: [] })
    if (path.endsWith('/'+id+'/status')) return ok({ status, subprocess_alive: active })
    return ok([])
  })
  vi.stubGlobal('fetch', fetchMock)
  await act(async () => { render(<><RunHistory embedded /><LLMResultsPanel /></>); await store.getState().loadLLMHistory(); await store.getState().loadStatus() })
  const rowButton = await screen.findByRole('button', { name: id })
  if (!state && !active) {
    expect(store.getState().status).toBe('idle')
    await act(async () => { fireEvent.click(rowButton) })
  }
  const live = await screen.findByRole('region', { name: 'Estado de la corrida' })
  const results = screen.getByRole('region', { name: 'Resumen de la corrida' })
  expect(fetchMock).toHaveBeenCalledWith('/api/generator/llm/runs/active')
  expect(fetchMock).toHaveBeenCalledWith(`/api/generator/llm/${state ? `milestones/${id}` : `runs/${id}/status`}`)
  const hist = rowButton.closest('tr').querySelector('[class*="gen-history-status-"]')
  const observed = [live.querySelector('strong').textContent, within(results).getByText('Estado').parentElement.querySelector('strong').textContent, hist.textContent]
  console.log('S2', name, JSON.stringify(observed), 'tooltip:', JSON.stringify(hist.title))
  expect(observed).toEqual([expected, reason ? `${expected} · motivo no reconocido` : expected, expected])
  expect(screen.getByTestId('milestone-stepper-block')).toHaveTextContent(`Actividad · fase actual: ${expected}`)
  if (reason) {
    expect(hist.title).toBe('motivo no reconocido')
    expect(screen.getByTestId('milestone-end-reason')).toHaveTextContent('Motivo de fin: motivo no reconocido')
    expect(document.body).not.toHaveTextContent(reason)
  }
})

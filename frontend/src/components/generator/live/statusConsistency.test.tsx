import { afterEach, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import LLMResultsPanel from '../LLMResultsPanel'
import RunHistory from '../RunHistory'
import { useGeneratorStore } from '../../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it.each([
  [{ status: 'in_progress', milestone_state: 'VALIDATING' }, 'milestone', 'stopped', { state: 'VALIDATING', shortlist: [] }, 'Validación sin terminar'],
  [{ status: 'completed' }, 'llm', 'idle', { status: 'completed' }, 'Completada'],
  [{ status: 'in_progress' }, 'llm', 'idle', { status: 'in_progress' }, 'Detenida'],
  [{ status: 'failed', milestone_state: 'FAILED', terminal_reason: 'FUTURE_REASON' }, 'milestone', 'error', { state: 'FAILED', shortlist: [], terminal_reason: 'FUTURE_REASON' }, 'Fallida'],
  [{ status: 'in_progress', milestone_state: 'VALIDATING' }, 'milestone', 'generating', { state: 'VALIDATING', shortlist: [] }, 'Validando (Replay)'],
] as const)('uses the same status in all views for %o', async (record, runType, status, response, label) => {
  const row = { ...record, run_id: 'run-1', run_type: 'llm' }
  useGeneratorStore.setState({ ...initial, runId: 'run-1', selectedRunId: 'run-1', runType, status, runHistory: [row], llmHistory: [row], loadHistory: vi.fn(), loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() } as any, true)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, status: 200, json: async () => url.includes('/active') ? { active: status === 'generating', run_id: 'run-1' } : url.includes('/capabilities') ? { milestone: runType === 'milestone', classic: runType === 'llm' } : url.includes('/iterations') ? [] : response })))
  render(<><LLMResultsPanel /><RunHistory embedded /></>)
  await waitFor(() => {
    expect(within(screen.getByRole('region', { name: 'Estado de la corrida' })).getAllByText(label).length).toBeGreaterThan(0)
    expect(within(screen.getByRole('region', { name: 'Resumen de la corrida' })).getByText(label, { exact: false })).toBeVisible()
    expect(within(screen.getByRole('button', { name: 'run-1' }).closest('tr')!).getByText(label)).toBeVisible()
  })
  if ('terminal_reason' in record) {
    expect(screen.queryByText(/FUTURE_REASON/)).not.toBeInTheDocument()
    expect(screen.queryByTitle('FUTURE_REASON')).not.toBeInTheDocument()
    expect(screen.getByTitle('motivo no reconocido')).toBeVisible()
  }
})

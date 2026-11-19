import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { DEFAULT_CONFIG, useGeneratorStore } from './useGenerator'

const initial = useGeneratorStore.getState()
const ready = { ready: true, cache: { ready: true }, provider: { configured: true, model_available: true } }
const oldProgress = { run_id: 'llm_old', run_type: 'llm', status: 'completed' }

beforeEach(() => {
  localStorage.setItem('rtbflow_active_llm_run_id', 'llm_old')
  useGeneratorStore.setState({ ...initial, runId: 'llm_old', selectedRunId: 'llm_old', runType: 'milestone', status: 'completed',
    config: { ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm, strategy_brief: 'Scalping' } } }, true)
})
afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); useGeneratorStore.setState(initial, true) })

it('keeps the launched milestone selected when stale completed progress arrives', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () =>
    url.endsWith('/preflight') ? ready : { run_id: 'llm_new' } })))
  await useGeneratorStore.getState().startLLMRun()
  useGeneratorStore.getState().syncProgress(oldProgress)
  expect(useGeneratorStore.getState()).toMatchObject({ runId: 'llm_new', selectedRunId: 'llm_new', runType: 'milestone', status: 'generating' })
  expect(localStorage.getItem('rtbflow_active_llm_run_id')).toBe('llm_new')
})

it('adopts the active milestone over stale selection on reload and ignores stale progress', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () =>
    ({ active: true, run_id: 'llm_new', status: 'in_progress', run_type: 'milestone' }) })))
  await useGeneratorStore.getState().loadStatus()
  useGeneratorStore.getState().syncProgress(oldProgress)
  expect(useGeneratorStore.getState()).toMatchObject({ runId: 'llm_new', selectedRunId: 'llm_new', runType: 'milestone', status: 'generating' })
  expect(localStorage.getItem('rtbflow_active_llm_run_id')).toBe('llm_new')
})

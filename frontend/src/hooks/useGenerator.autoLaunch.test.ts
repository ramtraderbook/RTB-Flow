import { afterEach, expect, it, vi } from 'vitest'
import { useGeneratorStore } from './useGenerator'
const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })
it('keeps a launched AUTO run when the LLM active probe returns an inactive failed milestone', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => String(url).endsWith('/run') ? { run_id: 'gen_new', total_strategies: 10 } : String(url).endsWith('/active') ? { active: false, run_id: 'llm_old', run_type: 'milestone', milestone_state: 'FAILED' } : { status: 'running', progress: { run_id: 'gen_new', status: 'backtesting' } } })))
  await useGeneratorStore.getState().startRun({ mode: 'auto' })
  await useGeneratorStore.getState().loadStatus()
  expect(useGeneratorStore.getState()).toMatchObject({ runId: 'gen_new', runType: 'auto' })
})

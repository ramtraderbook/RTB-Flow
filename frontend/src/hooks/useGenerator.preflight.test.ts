import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { DEFAULT_CONFIG, buildLLMRunBody, useGeneratorStore } from './useGenerator'

const initial = useGeneratorStore.getState()
const ready = { ready: true, cache: { ready: true, missing_dates: [] },
  provider: { configured: true, model_available: true },
  cost: { output_only_upper_usd: 1, max_budget_usd: 5, total_estimate_available: false } }

beforeEach(() => {
  useGeneratorStore.setState({ ...initial, config: { ...DEFAULT_CONFIG,
    llm: { ...DEFAULT_CONFIG.llm, strategy_brief: 'Order flow scalping' } } }, true)
})
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('serializes activity controls and requests the actual YAML response format', () => {
  const body = buildLLMRunBody(useGeneratorStore.getState().config)
  expect(body.designer.response_format).toBe('yaml_strategy')
  expect(body.run_config.screening_gates).toEqual({ min_trades_floor: 5, min_trades_per_day: 0.15,
    max_trades_per_day: 30, min_active_bucket_pct: 0.3 })
})

it('blocks launching if content coverage or provider readiness fails, keeping prior rows', async () => {
  const fetch = vi.fn(async (_url: string) => ({ ok: true, json: async () => ({ ...ready, ready: false,
    cache: { ready: false, missing_dates: ['2026-03-04'] } }) }))
  vi.stubGlobal('fetch', fetch)
  useGeneratorStore.setState({ llmIterations: [{ id: 1 }] })
  await useGeneratorStore.getState().startLLMRun()
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(String(fetch.mock.calls[0][0])).toContain('/llm/preflight')
  expect(useGeneratorStore.getState().llmIterations).toEqual([{ id: 1 }])
  expect(useGeneratorStore.getState().error).toMatch(/2026-03-04/)
})

it('fails closed on a failed preflight HTTP request', async () => {
  const fetch = vi.fn(async (_url: string) => ({ ok: false, status: 503, json: async () => ({ detail: 'Unavailable' }) }))
  vi.stubGlobal('fetch', fetch)
  await useGeneratorStore.getState().startLLMRun()
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(useGeneratorStore.getState().error).toMatch(/Unavailable/)
})

it('formats FastAPI validation errors as readable field messages', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 422, json: async () => ({ detail: [
    { loc: ['body', 'run_config', 'screening_gates', 'min_trades_floor'], msg: 'Input should be a valid integer' },
    { loc: ['body', 'designer', 'model'], msg: 'Invalid model' },
  ] }) })))
  await useGeneratorStore.getState().preflightLLMRun()
  expect(useGeneratorStore.getState().error).toBe('run_config.screening_gates.min_trades_floor: Input should be a valid integer; designer.model: Invalid model')
})

it('checks preflight before the milestone POST and retains the report', async () => {
  const fetch = vi.fn(async (url: string) => ({ ok: true, json: async () =>
    url.endsWith('/llm/preflight') ? ready : { run_id: 'new-run' } }))
  vi.stubGlobal('fetch', fetch)
  await useGeneratorStore.getState().startLLMRun()
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    '/api/generator/llm/preflight', '/api/generator/llm/milestones'])
  expect(useGeneratorStore.getState().llmPreflight).toEqual(ready)
  expect(useGeneratorStore.getState().runId).toBe('new-run')
})

it.each([
  [{ milestone_configured: false, engine_available: true, run_in_progress: null, config_errors: [] }, /validación fresca no está configurada/],
  [{ milestone_configured: true, engine_available: false, engine_message: 'NAUTILUS_VENV_PATH is not configured', run_in_progress: null, config_errors: [] }, /NAUTILUS_VENV_PATH/],
  [{ milestone_configured: true, engine_available: true, run_in_progress: 'llm_busy', config_errors: [] }, /llm_busy/],
  [{ milestone_configured: true, engine_available: true, run_in_progress: null, config_errors: ['date_from inválida'] }, /date_from inválida/],
])('explains each launch blocker reported by preflight without launching', async (launch, message) => {
  const fetch = vi.fn(async (_url: string) => ({ ok: true, json: async () => ({ ...ready, ready: false, launch }) }))
  vi.stubGlobal('fetch', fetch)
  await useGeneratorStore.getState().startLLMRun()
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(useGeneratorStore.getState().error).toMatch(message)
})

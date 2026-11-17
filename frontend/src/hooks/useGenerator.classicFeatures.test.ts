import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { DEFAULT_CONFIG, buildLLMRunBody, useGeneratorStore } from './useGenerator'

const initial = useGeneratorStore.getState()
const ready = { ready: true, cache: { ready: true }, provider: { configured: true, model_available: true } }
const flags = ['exploration_progress_v1', 'memory_evidence_tiers_v1', 'hypothesis_planner_v1', 'structured_strategy_draft_v1', 'hypothesis_critic_v1', 'research_record_v1', 'quality_dashboard_v1']
beforeEach(() => useGeneratorStore.setState({ ...initial, config: { ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm, strategy_brief: 'test' } } }, true))
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('keeps milestone body unchanged without feature fields', () => {
  const body = buildLLMRunBody(useGeneratorStore.getState().config)
  expect(body).not.toHaveProperty('generator_features')
  expect(body.designer).not.toHaveProperty('planner_mode')
})

it.each(flags)('sends only explicitly enabled %s in classic preflight and launch', async (flag) => {
  const fetch = vi.fn(async (url: string) => ({ ok: true, json: async () => url.endsWith('/preflight') ? ready : { run_id: 'llm_new' } }))
  vi.stubGlobal('fetch', fetch)
  useGeneratorStore.getState().setLLMConfig({ launch_lane: 'classic', features: { [flag]: true } })
  await useGeneratorStore.getState().startLLMRun()
  expect(fetch.mock.calls.map(([url]) => url)).toEqual(['/api/generator/llm/preflight', '/api/generator/llm/runs'])
  const calls = vi.mocked(fetch).mock.calls as any[]
  const body = JSON.parse(calls[0][1].body)
  expect(body.generator_features).toEqual({ [flag]: true })
  expect(body.designer.planner_mode).toBe(flag === 'hypothesis_planner_v1' ? 'separate' : undefined)
  expect(calls[0][1].body).toBe(calls[1][1].body)
  expect(useGeneratorStore.getState().runType).toBe('llm')
})

it('never falls back after a failed classic preflight', async () => {
  const fetch = vi.fn(async () => ({ ok: true, json: async () => ({ ...ready, ready: false }) }))
  vi.stubGlobal('fetch', fetch)
  useGeneratorStore.getState().setLLMConfig({ launch_lane: 'classic' })
  await useGeneratorStore.getState().startLLMRun()
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(useGeneratorStore.getState().status).toBe('error')
})

it('uses the launched run type for controls after changing the form lane', async () => {
  const fetch = vi.fn(async (url: string) => ({ ok: true, json: async () => url.endsWith('/preflight') ? ready : { run_id: 'llm_new' } }))
  vi.stubGlobal('fetch', fetch)
  useGeneratorStore.getState().setLLMConfig({ launch_lane: 'classic' })
  await useGeneratorStore.getState().startLLMRun()
  useGeneratorStore.getState().setLLMConfig({ launch_lane: 'milestone' })
  await useGeneratorStore.getState().pauseRun()
  await useGeneratorStore.getState().stopRun()
  expect(fetch.mock.calls.map(([url]) => url)).toContain('/api/generator/llm/runs/llm_new/pause')
  expect(fetch.mock.calls.map(([url]) => url)).toContain('/api/generator/llm/runs/llm_new/stop')
})

import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { DEFAULT_CONFIG, buildLLMRunBody, useGeneratorStore } from './useGenerator'

const initial = useGeneratorStore.getState()
const ready = { ready: true, cache: { ready: true }, provider: { configured: true, model_available: true } }
const flags = ['exploration_progress_v1', 'memory_evidence_tiers_v1', 'hypothesis_planner_v1', 'structured_strategy_draft_v1', 'hypothesis_critic_v1', 'research_record_v1', 'quality_dashboard_v1', 'system_prompt_v2_v1']
beforeEach(() => useGeneratorStore.setState({ ...initial, config: { ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm, strategy_brief: 'test' } } }, true))
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

// S1 changed this: the default milestone body now carries the v2 prompt flag (only it).
it('keeps milestone body free of classic feature fields', () => {
  const body = buildLLMRunBody(useGeneratorStore.getState().config) as any
  expect(body.generator_features).toEqual({ system_prompt_v2_v1: true })
  expect(body.designer).not.toHaveProperty('planner_mode')
})

it.each(flags)('sends only explicitly enabled %s in classic preflight and launch', async (flag) => {
  const fetch = vi.fn(async (url: string) => ({ ok: true, json: async () => url === '/api/generator/llm/preflight?lane=classic' ? ready : { run_id: 'llm_new' } }))
  vi.stubGlobal('fetch', fetch)
  useGeneratorStore.getState().setLLMConfig({ launch_lane: 'classic', features: { [flag]: true } })
  await useGeneratorStore.getState().startLLMRun()
  expect(fetch.mock.calls.map(([url]) => url)).toEqual(['/api/generator/llm/preflight?lane=classic', '/api/generator/llm/runs'])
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
  const fetch = vi.fn(async (url: string) => ({ ok: true, json: async () => url === '/api/generator/llm/preflight?lane=classic' ? ready : { run_id: 'llm_new' } }))
  vi.stubGlobal('fetch', fetch)
  useGeneratorStore.getState().setLLMConfig({ launch_lane: 'classic' })
  await useGeneratorStore.getState().startLLMRun()
  useGeneratorStore.getState().setLLMConfig({ launch_lane: 'milestone' })
  await useGeneratorStore.getState().pauseRun()
  await useGeneratorStore.getState().stopRun()
  expect(fetch.mock.calls.map(([url]) => url)).toContain('/api/generator/llm/runs/llm_new/pause')
  expect(fetch.mock.calls.map(([url]) => url)).toContain('/api/generator/llm/runs/llm_new/stop')
})

it.each([
  [{ hypothesis_planner_v1: true }, 'embedded', 'separate'],
  [{ hypothesis_planner_v1: true, structured_strategy_draft_v1: true }, 'embedded', 'embedded'],
  [{ hypothesis_planner_v1: true, structured_strategy_draft_v1: true }, 'separate', 'separate'],
])('builds planner_mode only from valid combinations (%o, %s)', (features, mode, expected) => {
  useGeneratorStore.getState().setLLMConfig({ launch_lane: 'classic', features, planner_mode: mode as 'separate' | 'embedded' })
  expect(buildLLMRunBody(useGeneratorStore.getState().config).designer.planner_mode).toBe(expected)
})

it.each([
  ['openai', { hypothesis_critic_v1: true }, true, 'llm'],
  ['anthropic', { hypothesis_critic_v1: true }, true, 'llm'],
  ['opencode_zen', { hypothesis_critic_v1: true }, true, undefined],
  ['openai', {}, true, undefined],
  ['openai', { hypothesis_critic_v1: true }, false, undefined],
])('sends critic_mode=llm only for supported providers with the critic on (%s)', (provider, features, critic_llm, expected) => {
  useGeneratorStore.getState().setLLMConfig({ launch_lane: 'classic', provider, features, critic_llm })
  expect(buildLLMRunBody(useGeneratorStore.getState().config).designer.critic_mode).toBe(expected)
})

it('never sends planner_mode or critic_mode on the milestone lane', () => {
  useGeneratorStore.getState().setLLMConfig({ launch_lane: 'milestone', features: { hypothesis_planner_v1: true, hypothesis_critic_v1: true },
    planner_mode: 'embedded', critic_llm: true, provider: 'openai' })
  const body = buildLLMRunBody(useGeneratorStore.getState().config)
  expect(body.designer).not.toHaveProperty('planner_mode')
  expect(body.designer).not.toHaveProperty('critic_mode')
})

it('defaults to DeepSeek V4.1 Flash on OpenCode Zen', () => {
  expect(DEFAULT_CONFIG.llm.provider).toBe('opencode_zen')
  expect(DEFAULT_CONFIG.llm.model).toBe('deepseek-v4.1-flash')
})

// Owner decision 2026-11-22: Anthropic is back in the Generator; only retired models stay hidden.
it('shows Anthropic and Claude models and hides only retired models', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => (url.endsWith('/providers')
    ? { providers: [{ provider: 'anthropic' }, { provider: 'opencode_zen' }, { provider: 'openai' }] }
    : { models: [{ model: 'deepseek-v4.1-flash', family: 'oss' }, { model: 'claude-opus-5', family: 'claude' },
        { model: 'qwen-old', family: 'oss', deprecated: true }, { model: 'glm-5.3', family: 'oss' }] }) })))
  await useGeneratorStore.getState().loadLLMProviders()
  expect(useGeneratorStore.getState().llmProviders).toEqual(['anthropic', 'opencode_zen', 'openai'])
  await useGeneratorStore.getState().loadLLMModels('opencode_zen')
  expect(useGeneratorStore.getState().llmModels.opencode_zen).toEqual(['deepseek-v4.1-flash', 'claude-opus-5', 'glm-5.3'])
})

// S1: A/B winner defaults (milestone lane, v2 prompt, DeepSeek V4.1 Flash on Zen).
it('defaults to the milestone lane, the v2 prompt and DeepSeek V4.1 Flash', () => {
  expect(DEFAULT_CONFIG.llm.launch_lane).toBe('milestone')
  expect(DEFAULT_CONFIG.llm.features.system_prompt_v2_v1).toBe(true)
  expect(DEFAULT_CONFIG.llm.provider).toBe('opencode_zen')
  expect(DEFAULT_CONFIG.llm.model).toBe('deepseek-v4.1-flash')
})

it('a default milestone body sends only the v2 prompt feature', () => {
  const body = buildLLMRunBody(useGeneratorStore.getState().config) as any
  expect(body.generator_features).toEqual({ system_prompt_v2_v1: true })
})

it('a milestone body without v2 sends no generator features', () => {
  const config = useGeneratorStore.getState().config
  const body = buildLLMRunBody({ ...config, llm: { ...config.llm, features: { system_prompt_v2_v1: false, hypothesis_planner_v1: true } } }) as any
  expect(body.generator_features).toBeUndefined()
})

it('a classic body keeps sending every selected feature, v2 included', () => {
  const config = useGeneratorStore.getState().config
  const body = buildLLMRunBody({ ...config, llm: { ...config.llm, launch_lane: 'classic', features: { system_prompt_v2_v1: true, hypothesis_planner_v1: true } } }) as any
  expect(body.generator_features).toEqual({ system_prompt_v2_v1: true, hypothesis_planner_v1: true })
})

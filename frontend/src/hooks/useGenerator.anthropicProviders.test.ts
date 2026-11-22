import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { DEFAULT_CONFIG, useGeneratorStore } from './useGenerator'

const initial = useGeneratorStore.getState()

beforeEach(() => {
  useGeneratorStore.setState({ ...initial, llmProviders: [], llmModels: {}, config: { ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm } } }, true)
})
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('includes Anthropic alongside other returned providers', async () => {
  const fetch = vi.fn(async () => ({ ok: true, json: async () => ({ providers: [{ provider: 'opencode_zen' }, { provider: 'anthropic' }, 'openai'] }) }))
  vi.stubGlobal('fetch', fetch)
  await useGeneratorStore.getState().loadLLMProviders()
  expect(fetch).toHaveBeenCalledWith('/api/generator/llm/providers')
  expect(useGeneratorStore.getState().llmProviders).toEqual(['opencode_zen', 'anthropic', 'openai'])
})

it('includes the Anthropic 5.5 models and other active catalog models', async () => {
  const models = ['claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5', 'claude-fable-5-2']
  const fetch = vi.fn(async () => ({ ok: true, json: async () => ({ models: models.map((model) => ({ model })) }) }))
  vi.stubGlobal('fetch', fetch)
  await useGeneratorStore.getState().loadLLMModels('anthropic')
  expect(fetch).toHaveBeenCalledWith('/api/generator/llm/models?provider=anthropic')
  expect(useGeneratorStore.getState().llmModels.anthropic).toEqual(models)
})

it('includes Claude models returned for Zen while preserving deprecated filtering', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ models: [
    { model: 'deepseek-v4.1-flash' }, { model: 'claude-sonnet-5-5' }, 'claude-opus-5-5',
    { model: 'old-model', deprecated: true },
  ] }) })))
  await useGeneratorStore.getState().loadLLMModels('opencode_zen')
  expect(useGeneratorStore.getState().llmModels.opencode_zen).toEqual(['deepseek-v4.1-flash', 'claude-sonnet-5-5', 'claude-opus-5-5'])
})

it('keeps the default provider and model when loading providers and models', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => url.endsWith('/providers')
    ? { providers: [{ provider: 'opencode_zen' }, { provider: 'anthropic' }] }
    : { models: [{ model: 'deepseek-v4.1-flash' }] } })))
  await useGeneratorStore.getState().loadLLMProviders()
  await useGeneratorStore.getState().loadLLMModels('opencode_zen')
  expect(useGeneratorStore.getState().config.llm).toMatchObject({ provider: 'opencode_zen', model: 'deepseek-v4.1-flash' })
})

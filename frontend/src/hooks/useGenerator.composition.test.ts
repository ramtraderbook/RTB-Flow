import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import useGenerator, { buildLLMRunBody, DEFAULT_CONFIG, useGeneratorStore } from './useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true); localStorage.clear() })

describe('LLM launch POST', () => {
  it.each([false, true])('posts the final request with composition enabled=%s', async (enabled) => {
    const composition = { enabled, required_modules: ['technical'], required_indicator_patterns: [' rsi_* ', ''], forbidden_indicator_patterns: [' ', ' *vwap* '] }
    const config = structuredClone(DEFAULT_CONFIG)
    config.llm.strategy_brief = 'scalping'
    config.llm.composition = composition
    useGeneratorStore.setState({ config })
    const fetchMock = vi.fn(async (url: string) => ({ ok: true, json: async () => url.includes('/preflight')
      ? { ready: true, cache: { ready: true }, provider: { configured: true, model_available: true } }
      : { run_id: 'mock-run' } }))
    vi.stubGlobal('fetch', fetchMock)
    const { result } = renderHook(() => useGenerator())
    await act(async () => { await result.current.startLLMRun() })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][]
    expect(calls[0][0]).toBe('/api/generator/llm/preflight')
    expect(calls[1][0]).toBe('/api/generator/llm/milestones')
    expect(calls[1][1].method).toBe('POST')
    expect(calls[1][1].headers).toEqual({ 'Content-Type': 'application/json' })
    expect(calls[1][1].body).toBe(calls[0][1].body)
    const body = JSON.parse(calls[1][1].body as string)
    expect(body).toEqual(buildLLMRunBody(config))
    if (enabled) expect(body.run_config.composition).toEqual({ required_modules: ['technical'], required_indicator_patterns: ['rsi_*'], forbidden_indicator_patterns: ['*vwap*'] })
    else expect(body.run_config).not.toHaveProperty('composition')
    expect(result.current.runId).toBe('mock-run')
  })
})

describe('LLM composition body', () => {
  it('matches the exact baseline default request bytes', () => {
    const expected = `{"generator_features":{"system_prompt_v2_v1":true},"strategy_brief":"","run_config":{"direction":"LONG","trigger_timeframes":["5m","15m","1h"],"context_timeframes":["4h","1D"],"backtest_mode":"precise","date_from":"2025-10-01","date_to":"2026-04-10","max_iterations":25,"initial_capital":1000,"leverage":1,"sizing_mode":"fixed_usd","sizing_params":{"fixed_usd_amount":250},"exit_constraints":{"sl_range":[1,1.5],"tp1_range":[1.5,3],"tp2_range":[2.5,5],"trailing_types":["breakeven","structure"],"max_hold_range":[7200,43200],"tp1_close_range":[50,100],"exit_on_exhaustion":"deny","context_invalidation":"deny"},"fitness_targets":{"min_pf":1,"max_dd":25,"min_trades":10,"min_win_rate":0,"max_consec_loss":15,"min_avg_pnl":0,"min_avg_pnl_enabled":false,"max_stagnation":100,"min_payout":0},"screening_gates":{"min_trades_floor":5,"min_trades_per_day":0.15,"max_trades_per_day":30,"min_active_bucket_pct":0.3},"indicator_filters":{"modules":["general","orderflow","technical"],"families":null,"exclude":[]},"use_memory":false,"memory_top_n":5,"memory_mode":"off","enabled_archetypes":null},"designer":{"provider":"opencode_zen","model":"deepseek-v4.1-flash","temperature":0.7,"temperature_override":false,"max_tokens":8192,"response_format":"yaml_strategy","target_passed":3,"max_budget_usd":5,"max_consecutive_failures":12,"no_improvement_patience":15,"dry_run":false}}`
    expect(JSON.stringify(buildLLMRunBody(JSON.parse(JSON.stringify(DEFAULT_CONFIG))))).toBe(expected)
  })
  it('keeps the default JSON unchanged when disabled or enabled but empty', () => {
    const baseline = JSON.stringify(buildLLMRunBody(DEFAULT_CONFIG))
    const empty = { enabled: true, required_modules: [], required_indicator_patterns: [], forbidden_indicator_patterns: [] }
    expect(JSON.stringify(buildLLMRunBody({ ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm, composition: empty } }))).toBe(baseline)
    expect(JSON.stringify(buildLLMRunBody({ ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm, composition: { ...empty, enabled: false } } }))).toBe(baseline)
  })
  it('normalizes patterns for both preflight and launch without mutating editor state', () => {
    const composition = { enabled: true, required_modules: ['technical'], required_indicator_patterns: [' rsi_* ', ' ', ''], forbidden_indicator_patterns: ['', ' *vwap* ', ''] }
    const body = buildLLMRunBody({ ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm, composition } })
    expect((body.run_config as any).composition).toEqual({ required_modules: ['technical'], required_indicator_patterns: ['rsi_*'], forbidden_indicator_patterns: ['*vwap*'] })
    expect(composition.required_indicator_patterns).toEqual([' rsi_* ', ' ', ''])
    const empty = { ...composition, required_modules: [], required_indicator_patterns: [' ', ''], forbidden_indicator_patterns: [''] }
    expect(JSON.stringify(buildLLMRunBody({ ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm, composition: empty } }))).toBe(JSON.stringify(buildLLMRunBody(DEFAULT_CONFIG)))
  })
  it('sends enabled nonempty composition without UI state', () => {
    const composition = { enabled: true, required_modules: ['technical'], required_indicator_patterns: ['rsi_*'], forbidden_indicator_patterns: ['*vwap*'] }
    const body = buildLLMRunBody({ ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm, composition } })
    expect((body.run_config as any).composition).toEqual({ required_modules: ['technical'], required_indicator_patterns: ['rsi_*'], forbidden_indicator_patterns: ['*vwap*'] })
  })
})

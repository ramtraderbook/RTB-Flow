import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { DEFAULT_CONFIG, buildLLMRunBody, useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('request bodies are unchanged by fidelity UI', async () => {
  const config = { ...DEFAULT_CONFIG, notification_sound_enabled: false, llm: { ...DEFAULT_CONFIG.llm, strategy_brief: 'scalping' } }
  const llmExpected = {
    generator_features: { system_prompt_v2_v1: true }, strategy_brief: 'scalping',
    run_config: {
      direction: 'LONG', trigger_timeframes: ['5m', '15m', '1h'], context_timeframes: ['4h', '1D'], backtest_mode: 'precise',
      date_from: '2025-10-01', date_to: '2026-04-10', max_iterations: 25, initial_capital: 1000, leverage: 1,
      sizing_mode: 'fixed_usd', sizing_params: { fixed_usd_amount: 250 },
      exit_constraints: { sl_range: [1, 1.5], tp1_range: [1.5, 3], tp2_range: [2.5, 5], trailing_types: ['breakeven', 'structure'], max_hold_range: [7200, 43200], tp1_close_range: [50, 100], exit_on_exhaustion: 'deny', context_invalidation: 'deny' },
      fitness_targets: { min_pf: 1, max_dd: 25, min_trades: 10, min_win_rate: 0, max_consec_loss: 15, min_avg_pnl: 0, min_avg_pnl_enabled: false, max_stagnation: 100, min_payout: 0 },
      screening_gates: { min_trades_floor: 5, min_trades_per_day: 0.15, max_trades_per_day: 30, min_active_bucket_pct: 0.3 },
      indicator_filters: { modules: ['general', 'orderflow', 'technical'], families: null, exclude: [] },
      use_memory: false, memory_top_n: 5, memory_mode: 'off', enabled_archetypes: null,
    },
    designer: { provider: 'opencode_zen', model: 'deepseek-v4.1-flash', temperature: 0.7, temperature_override: false, max_tokens: 8192, response_format: 'yaml_strategy', target_passed: 3, max_budget_usd: 5, max_consecutive_failures: 12, no_improvement_patience: 15, dry_run: false },
  }
  expect(buildLLMRunBody({ ...config, llm: { ...config.llm, launch_lane: 'classic' } })).toEqual(llmExpected)
  expect(buildLLMRunBody({ ...config, llm: { ...config.llm, launch_lane: 'milestone' } })).toEqual(llmExpected)
  const fetcher = vi.fn(async (_url: string, _init?: RequestInit) => ({ ok: true, json: async () => ({ run_id: 'test' }) }))
  vi.stubGlobal('fetch', fetcher)
  useGeneratorStore.setState({ config, status: 'idle', loading: false })
  render(<ConfigPanel mode="auto" />)
  fireEvent.click(screen.getByRole('button', { name: 'Lanzar búsqueda AUTO' }))
  await waitFor(() => expect(fetcher).toHaveBeenCalled())
  const post = fetcher.mock.calls.find(([url]: any) => url === '/api/generator/run') as any
  expect(JSON.parse(post[1].body)).toEqual({
    mode: 'auto', combinator: { modules: ['orderflow'], num_indicators: [2, 3], direction: 'LONG', timeframes: ['5m', '15m'], allowed_market_modes: ['TRENDING_BULLISH', 'RANGE'], backtest_mode: 'precise', sl_range: [0.3, 0.8], sl_step: 0.1, tp_type: 'rr_ratio', tp1_range: [2, 3.5], tp2_range: [2, 3.5], max_hold_range: [1200, 3600], trailing_enabled: true, trailing_type: 'structure', max_strategies: 50, sizing_mode: 'convergence', base_pct: 5, per_extra_optional: 2, max_pct: 10, fixed_usd_amount: 250 },
    date_from: '2025-10-01', date_to: '2026-04-10', initial_capital: 1000, leverage: 1, slippage_pct: 0.01, taker_fee: 0.00055, maker_fee: 0.0002,
    min_profit_factor: 1, max_drawdown_pct: 15, min_trades: 30, min_win_rate: 0, max_consecutive_losses: 15, min_avg_trade_pnl: 0, min_avg_trade_pnl_enabled: false,
    screening_gates: { min_trades_floor: 5, min_trades_per_day: 0.15, max_trades_per_day: 30, min_active_bucket_pct: 0.3 }, max_stagnation_pct: 100, shuffle: true, seed: null,
  })
})

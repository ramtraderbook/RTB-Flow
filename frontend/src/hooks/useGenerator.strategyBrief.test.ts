import { describe, expect, it } from 'vitest'

import {
  buildLLMRunBody,
  DEFAULT_CONFIG,
  LLM_MILESTONE_ENDPOINT,
  orderMilestoneResults,
  projectMilestoneResults,
} from './useGenerator'


describe('LLM run request contract', () => {
  it('uses the designer token default and preserves an explicit value', () => {
    const config = structuredClone(DEFAULT_CONFIG)
    expect(buildLLMRunBody(config).designer.max_tokens).toBe(8192)
    config.llm.max_tokens = 2048
    expect(buildLLMRunBody(config).designer.max_tokens).toBe(2048)
  })
  it('always requests the precise catalog, including legacy fast configuration', () => {
    expect(DEFAULT_CONFIG.llm.backtest_mode).toBe('precise')
    const config = structuredClone(DEFAULT_CONFIG)
    config.llm.backtest_mode = 'fast'
    expect(buildLLMRunBody(config).run_config.backtest_mode).toBe('precise')
  })

  it('sends the bounded strategy brief and the API patience field name', () => {
    const config = structuredClone(DEFAULT_CONFIG)
    config.llm.strategy_brief = 'Fade a failed breakout after ask absorption.'
    config.llm.no_improvement_patience = 23

    const body = buildLLMRunBody(config)

    expect(body.strategy_brief).toBe('Fade a failed breakout after ask absorption.')
    expect(body.designer.no_improvement_patience).toBe(23)
    expect(body.designer).not.toHaveProperty('patience')
  })

  it('uses the server-owned milestone and preserves its durable rank', () => {
    expect(LLM_MILESTONE_ENDPOINT).toBe('/llm/milestones')
    const rows = [
      { rank: 2, fitness_score: 999, strategy_name: 'b' },
      { rank: 1, fitness_score: -999, strategy_name: 'a' },
    ]
    expect(orderMilestoneResults(rows).map((row) => row.strategy_name)).toEqual(['a', 'b'])
  })

  it('projects content-bound milestone rows without legacy financial authority', () => {
    const rows = projectMilestoneResults([
      {
        rank: 2,
        strategy_id: 8,
        strategy_name: 'candidate-b',
        canonical_yaml_sha256: 'b'.repeat(64),
        result_class: 'SCREENING',
        fitness_score: 999,
        metrics: { total_pnl: 999 },
      },
      {
        rank: 1,
        strategy_id: 7,
        strategy_name: 'candidate-a',
        canonical_yaml_sha256: 'a'.repeat(64),
        result_class: 'VALIDATED',
      },
    ])

    expect(rows.map((row) => row.strategy_name)).toEqual(['candidate-a', 'candidate-b'])
    expect(rows[0]).toMatchObject({
      id: 7,
      rank: 1,
      canonical_yaml_sha256: 'a'.repeat(64),
      result_class: 'VALIDATED',
    })
    expect(rows[0]).not.toHaveProperty('fitness_score')
    expect(rows[0]).not.toHaveProperty('metrics')
  })

  it('preserves a different valid brief instead of substituting a default', () => {
    const config = structuredClone(DEFAULT_CONFIG)
    config.llm.strategy_brief = 'Trade long continuation from weekly VWAP support.'

    expect(buildLLMRunBody(config).strategy_brief).toBe(
      'Trade long continuation from weekly VWAP support.',
    )
  })

  it('does not rewrite the original natural-language instruction', () => {
    const config = structuredClone(DEFAULT_CONFIG)
    config.llm.strategy_brief = '  Keep this spacing\nand newline  '
    expect(buildLLMRunBody(config).strategy_brief).toBe('  Keep this spacing\nand newline  ')
  })
})

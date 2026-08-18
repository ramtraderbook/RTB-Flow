import { describe, expect, it } from 'vitest'

import { buildLLMRunBody, DEFAULT_CONFIG } from './useGenerator'


describe('LLM run request contract', () => {
  it('sends the bounded strategy brief and the API patience field name', () => {
    const config = structuredClone(DEFAULT_CONFIG)
    config.llm.strategy_brief = 'Fade a failed breakout after ask absorption.'
    config.llm.no_improvement_patience = 23

    const body = buildLLMRunBody(config)

    expect(body.strategy_brief).toBe('Fade a failed breakout after ask absorption.')
    expect(body.designer.no_improvement_patience).toBe(23)
    expect(body.designer).not.toHaveProperty('patience')
  })

  it('preserves a different valid brief instead of substituting a default', () => {
    const config = structuredClone(DEFAULT_CONFIG)
    config.llm.strategy_brief = 'Trade long continuation from weekly VWAP support.'

    expect(buildLLMRunBody(config).strategy_brief).toBe(
      'Trade long continuation from weekly VWAP support.',
    )
  })
})

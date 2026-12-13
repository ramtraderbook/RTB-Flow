import { describe, expect, it } from 'vitest'
import { DEFAULT_CONFIG } from '../../../hooks/useGenerator'
import { changeCountLabel, changesFromDefault, groupChangeCount } from './changeCounters'

describe('change counters', () => {
  it('counts changed values against defaults and returns to zero on restoration', () => {
    const config = structuredClone(DEFAULT_CONFIG)
    expect(groupChangeCount(config, 'model')).toBe(0)
    config.llm.max_budget_usd = 6
    expect(groupChangeCount(config, 'model')).toBe(1)
    expect(changeCountLabel(1)).toBe('1 cambio')
    expect(changesFromDefault(config)).toContainEqual({ field: 'llm.max_budget_usd', initial: 5, current: 6 })
    config.llm.max_budget_usd = DEFAULT_CONFIG.llm.max_budget_usd
    expect(groupChangeCount(config, 'model')).toBe(0)
    expect(changeCountLabel(0)).toBe('0 cambios')
  })
})

import { describe, expect, it } from 'vitest'
import { DEFAULT_CONFIG } from '../../../hooks/useGenerator'
import { autoChangesFromDefault, autoGroupChangeCount, changeCountLabel, changesFromDefault, groupChangeCount } from './changeCounters' 

describe('change counters', () => {
  it('tracks AUTO changes against AUTO defaults by group and clears after restoration', () => {
    const config = structuredClone(DEFAULT_CONFIG)
    expect(autoChangesFromDefault(config)).toEqual([])
    config.combinator.direction = 'BOTH'
    config.max_drawdown_pct = 25
    config.min_trades = 10
    expect(autoGroupChangeCount(config, 'market')).toBe(1)
    expect(autoGroupChangeCount(config, 'fitness')).toBe(2)
    expect(autoChangesFromDefault(config)).toEqual(expect.arrayContaining([
      { field: 'combinator.direction', initial: 'LONG', current: 'BOTH' },
      { field: 'max_drawdown_pct', initial: 15, current: 25 },
      { field: 'min_trades', initial: 30, current: 10 },
    ]))
    Object.assign(config, structuredClone(DEFAULT_CONFIG))
    expect(autoChangesFromDefault(config)).toEqual([])
  })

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

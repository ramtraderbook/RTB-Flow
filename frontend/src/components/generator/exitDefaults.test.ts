import { describe, expect, it } from 'vitest'
import { DEFAULT_CONFIG } from '../../hooks/useGenerator'

describe('generator exit defaults', () => {
  it('uses the wider exit exploration bands', () => {
    expect(DEFAULT_CONFIG.llm.exit_constraints).toEqual({
      sl_range: [1.0, 1.5], tp1_range: [1.5, 3.0], tp2_range: [2.5, 5.0],
      trailing_types: ['breakeven', 'structure'], max_hold_range: [7200, 43200],
      tp1_close_range: [50.0, 100.0], exit_on_exhaustion: 'deny', context_invalidation: 'deny',
    })
  })
})

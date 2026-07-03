/**
 * Tests for clampRangePair — shared min/max range guard used by ConfigPanel's
 * combinator AUTO ranges and LLM exit_constraints ranges (JD Round 3 B-1 FIX 3).
 *
 * Rule (mirrors the already-correct num_indicators pattern):
 * - Editing index 0 (MIN): new min = value; new max = Math.max(value, old max)
 * - Editing index 1 (MAX): new max = value; new min = Math.min(old min, value)
 * This guarantees min <= max is never violated, regardless of edit order.
 */
import { describe, it, expect } from 'vitest'
import { clampRangePair } from './rangeHelpers'

describe('clampRangePair', () => {
  it('editing MIN below current MAX leaves MAX untouched', () => {
    expect(clampRangePair([0.3, 1.5], 0, 0.5)).toEqual([0.5, 1.5])
  })

  it('editing MIN above current MAX pushes MAX up to match', () => {
    expect(clampRangePair([0.3, 1.5], 0, 2.0)).toEqual([2.0, 2.0])
  })

  it('editing MAX above current MIN leaves MIN untouched', () => {
    expect(clampRangePair([0.3, 1.5], 1, 2.0)).toEqual([0.3, 2.0])
  })

  it('editing MAX below current MIN pulls MIN down to match', () => {
    expect(clampRangePair([0.3, 1.5], 1, 0.1)).toEqual([0.1, 0.1])
  })

  it('normal in-range edits are left intact', () => {
    expect(clampRangePair([7200, 28800], 0, 10000)).toEqual([10000, 28800])
    expect(clampRangePair([7200, 28800], 1, 20000)).toEqual([7200, 20000])
  })
})

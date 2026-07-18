/**
 * chartData.test.ts — spe-ui-upgrade FRONT 2 (data-viz) coverage for the
 * pure grouping helpers that feed `OutcomeComparisonBars`/`SeasonalBars`.
 */
import { describe, it, expect } from 'vitest'
import { findOutcomeSiblings, buildSeasonalBuckets } from './chartData'
import type { NormalizedCell } from '../../hooks/useSetupProbability'

function cell(overrides: Partial<NormalizedCell>): NormalizedCell {
  return {
    cell_key: 'x',
    filters: {},
    n: 100,
    p_hat: 0.5,
    ci_low: 0.4,
    ci_high: 0.6,
    ci_method: 'wilson',
    status: 'OK',
    descriptives: null,
    confirmation: null,
    precondition: null,
    outcome_key: null,
    n_success: null,
    ...overrides,
  }
}

describe('findOutcomeSiblings', () => {
  const CTX = { opening_context: 'ABOVE_PRIOR_VAH' }

  it('groups cells sharing every filter except outcome_key', () => {
    const target = cell({ cell_key: 'A::break_both', filters: { ...CTX, outcome_key: 'break_both' } })
    const sibling1 = cell({
      cell_key: 'A::break_only_one_va_extreme',
      filters: { ...CTX, outcome_key: 'break_only_one_va_extreme' },
    })
    const sibling2 = cell({ cell_key: 'A::walks_va_end_to_end', filters: { ...CTX, outcome_key: 'walks_va_end_to_end' } })
    const unrelated = cell({
      cell_key: 'B::break_both',
      filters: { opening_context: 'BELOW_PRIOR_VAL', outcome_key: 'break_both' },
    })

    const result = findOutcomeSiblings(target, [target, sibling1, sibling2, unrelated])

    expect(result.map((c) => c.cell_key)).toEqual(['A::break_both', 'A::break_only_one_va_extreme', 'A::walks_va_end_to_end'])
  })

  it('returns [] when there is nothing to compare (only 1 outcome in the context)', () => {
    const target = cell({ cell_key: 'A::break_both', filters: { ...CTX, outcome_key: 'break_both' } })
    expect(findOutcomeSiblings(target, [target])).toEqual([])
  })

  it('never mixes a conditional (dynamic/sequential) cell into the comparison', () => {
    const target = cell({ cell_key: 'A::break_both', filters: { ...CTX, outcome_key: 'break_both' } })
    const conditional = cell({ cell_key: 'va|vah_first::break_val', filters: { ...CTX, outcome_key: 'break_val' } })
    expect(findOutcomeSiblings(target, [target, conditional])).toEqual([])
  })

  it('returns [] for a null cell (never fabricates)', () => {
    expect(findOutcomeSiblings(null, [cell({})])).toEqual([])
  })
})

describe('buildSeasonalBuckets', () => {
  it('extracts the unstratified month buckets, sorted numerically', () => {
    const cells: NormalizedCell[] = [
      cell({ cell_key: '10::hit_rate_positive', filters: { bucket_type: 'month', bucket_value: '10', outcome_key: 'hit_rate_positive' } }),
      cell({ cell_key: '02::hit_rate_positive', filters: { bucket_type: 'month', bucket_value: '02', outcome_key: 'hit_rate_positive' } }),
      // per-year stratified — must be EXCLUDED (different, narrower aggregate).
      cell({
        cell_key: '10::hit_rate_positive::year=2026',
        filters: { bucket_type: 'month', bucket_value: '10', outcome_key: 'hit_rate_positive', year: '2026' },
      }),
      // a different bucket_type — must be EXCLUDED.
      cell({ cell_key: '3::hit_rate_positive', filters: { bucket_type: 'weekday', bucket_value: '3', outcome_key: 'hit_rate_positive' } }),
    ]

    const buckets = buildSeasonalBuckets(cells, 'month')

    expect(buckets.map((b) => b.key)).toEqual(['02', '10'])
    expect(buckets.map((b) => b.label)).toEqual(['Feb', 'Oct'])
  })

  it('returns [] when there are no matching buckets (never fabricates)', () => {
    expect(buildSeasonalBuckets([cell({ filters: { opening_context: 'X' } })], 'month')).toEqual([])
  })

  it('JD FIX U8 — filters by a single outcome_key so a second seasonal outcome never mixes in', () => {
    const cells: NormalizedCell[] = [
      cell({ cell_key: '10::hit_rate_positive', filters: { bucket_type: 'month', bucket_value: '10', outcome_key: 'hit_rate_positive' } }),
      // a hypothetical future second seasonal outcome sharing the SAME bucket_value — must be EXCLUDED
      // when a specific outcomeKey is requested (would otherwise collide on `key`/React key).
      cell({ cell_key: '10::other_outcome', filters: { bucket_type: 'month', bucket_value: '10', outcome_key: 'other_outcome' } }),
    ]

    expect(buildSeasonalBuckets(cells, 'month', 'hit_rate_positive').map((b) => b.key)).toEqual(['10'])
    expect(buildSeasonalBuckets(cells, 'month', 'other_outcome').map((b) => b.key)).toEqual(['10'])
    expect(buildSeasonalBuckets(cells, 'month').length).toBe(2)
  })

  it('JD FIX U8 — never mixes a conditional (dynamic/sequential) cell into seasonal buckets', () => {
    const cells: NormalizedCell[] = [
      cell({
        cell_key: 'seasonal|precond::hit_rate_positive',
        filters: { bucket_type: 'month', bucket_value: '10', outcome_key: 'hit_rate_positive' },
      }),
    ]
    expect(buildSeasonalBuckets(cells, 'month', 'hit_rate_positive')).toEqual([])
  })
})

/**
 * Tests for tradeMatcher.js
 *
 * Coverage (spec REQ-002, scenarios 2.1-2.9 + REQ-008 determinism):
 * - 2.1 exact match, 2.2 within tolerance, 2.3 beyond tolerance orphans,
 * - 2.4 strategy mismatch (caller-level, not enforced by matcher itself — see ADR-D2),
 * - 2.5 direction mismatch, 2.6 per-side orphan, 2.7 tie-break determinism,
 * - 2.8 greedy no-reuse, 2.9 empty inputs, mixed time units, 8.1 double-run identical.
 */
import { describe, it, expect } from 'vitest'
import { toEpochMs, matchTrades } from './tradeMatcher'

function bt(id, overrides = {}) {
  return {
    id,
    direction: 'LONG',
    entry_time: 1700000000000,
    exit_time: 1700001000000,
    entry_price: 50000,
    exit_price: 50500,
    pnl_net: 100,
    pnl_pct: 1.0,
    exit_reason: 'take_profit',
    duration_seconds: 1000,
    convergence_score: 5,
    ...overrides,
  }
}

function pt(id, overrides = {}) {
  return {
    id,
    direction: 'LONG',
    entry_time: 1700000000000,
    exit_time: 1700001000000,
    entry_price: 50010,
    exit_price: 50490,
    pnl_net: 95,
    pnl_pct: 0.95,
    exit_reason: 'take_profit',
    duration_seconds: 1000,
    convergence_score: 5,
    ...overrides,
  }
}

describe('toEpochMs', () => {
  it('passes through a millisecond number unchanged', () => {
    expect(toEpochMs(1700000000000)).toBe(1700000000000)
  })

  it('converts a second-precision number to ms', () => {
    // 1700000000 seconds is a plausible unix-seconds timestamp (year 2023)
    expect(toEpochMs(1700000000)).toBe(1700000000000)
  })

  it('parses an ISO string', () => {
    expect(toEpochMs('2023-11-14T22:13:20.000Z')).toBe(Date.parse('2023-11-14T22:13:20.000Z'))
  })

  it('returns NaN for null/undefined/invalid', () => {
    expect(Number.isNaN(toEpochMs(null))).toBe(true)
    expect(Number.isNaN(toEpochMs(undefined))).toBe(true)
    expect(Number.isNaN(toEpochMs('not-a-date'))).toBe(true)
  })
})

describe('matchTrades', () => {
  it('2.1 pairs trades with identical direction and entry_time', () => {
    const b = [bt(1)]
    const p = [pt(1)]
    const result = matchTrades(b, p)
    expect(result.matched).toHaveLength(1)
    expect(result.matched[0].backtestTrade.id).toBe(1)
    expect(result.matched[0].paperTrade.id).toBe(1)
    expect(result.unmatchedBacktest).toHaveLength(0)
    expect(result.unmatchedPaper).toHaveLength(0)
  })

  it('2.2 pairs trades within tolerance (45s <= 60s default)', () => {
    const b = [bt(1)]
    const p = [pt(1, { entry_time: 1700000000000 + 45_000 })]
    const result = matchTrades(b, p)
    expect(result.matched).toHaveLength(1)
  })

  it('2.3 beyond tolerance leaves both sides unmatched', () => {
    const b = [bt(1)]
    const p = [pt(1, { entry_time: 1700000000000 + 61_000 })]
    const result = matchTrades(b, p)
    expect(result.matched).toHaveLength(0)
    expect(result.unmatchedBacktest).toHaveLength(1)
    expect(result.unmatchedPaper).toHaveLength(1)
  })

  it('2.5 direction mismatch never pairs regardless of proximity', () => {
    const b = [bt(1, { direction: 'LONG' })]
    const p = [pt(1, { direction: 'SHORT' })]
    const result = matchTrades(b, p)
    expect(result.matched).toHaveLength(0)
    expect(result.unmatchedBacktest).toHaveLength(1)
    expect(result.unmatchedPaper).toHaveLength(1)
  })

  it('2.6 per-side orphan with no counterpart at all', () => {
    const b = [bt(1), bt(2, { entry_time: 1700000000000 + 500_000 })]
    const p = [pt(1)]
    const result = matchTrades(b, p)
    expect(result.matched).toHaveLength(1)
    expect(result.matched[0].backtestTrade.id).toBe(1)
    expect(result.unmatchedBacktest).toHaveLength(1)
    expect(result.unmatchedBacktest[0].id).toBe(2)
    expect(result.unmatchedPaper).toHaveLength(0)
  })

  it('2.7 tie-break determinism: nearest entry_time, then smaller epoch/id on exact tie', () => {
    // Backtest trade at t=0. Two paper candidates equidistant in time (+-10s)
    // are NOT actually equidistant to different picks since |Δ| differs; construct
    // a genuine tie: two paper trades at the exact same |Δ| distance.
    const b = [bt(1, { entry_time: 1700000000000 })]
    const p = [
      pt(10, { entry_time: 1700000000000 - 10_000 }), // Δ=10s, earlier epoch
      pt(20, { entry_time: 1700000000000 + 10_000 }), // Δ=10s, later epoch
    ]
    const result = matchTrades(b, p)
    expect(result.matched).toHaveLength(1)
    // Tie-break: smaller paper epoch wins → id 10 (earlier candidate)
    expect(result.matched[0].paperTrade.id).toBe(10)
    expect(result.unmatchedPaper).toHaveLength(1)
    expect(result.unmatchedPaper[0].id).toBe(20)
  })

  it('2.7b running the matcher twice on the same input yields identical pairing', () => {
    const b = [bt(1), bt(2, { entry_time: 1700000000000 + 200_000 })]
    const p = [pt(1), pt(2, { entry_time: 1700000000000 + 200_000 })]
    const r1 = matchTrades(b, p)
    const r2 = matchTrades(b, p)
    expect(r1.matched.map((m) => [m.backtestTrade.id, m.paperTrade.id])).toEqual(
      r2.matched.map((m) => [m.backtestTrade.id, m.paperTrade.id]),
    )
  })

  it('2.8 greedy consumption: a paired trade is not reused for a second pairing', () => {
    const b = [
      bt(1, { entry_time: 1700000000000 }),
      bt(2, { entry_time: 1700000000000 + 5_000 }),
    ]
    const p = [pt(1, { entry_time: 1700000000000 })]
    const result = matchTrades(b, p)
    expect(result.matched).toHaveLength(1)
    // The single paper trade should pair with the closest backtest trade (id 1),
    // and NOT be reused for backtest trade 2.
    expect(result.matched[0].backtestTrade.id).toBe(1)
    expect(result.unmatchedBacktest).toHaveLength(1)
    expect(result.unmatchedBacktest[0].id).toBe(2)
  })

  it('2.10 global-nearest assignment: an earlier backtest trade must not steal a paper trade that belongs to a later one (JD R3 FIX 2)', () => {
    // bt1@T, bt2@T+50s, pt@T+45s, tolerance 60s.
    // Greedy-by-backtest-order would match bt1<->pt (Δ45s) leaving bt2 orphaned,
    // even though bt2<->pt (Δ5s) is the objectively closer pairing.
    const b = [
      bt(1, { entry_time: 1700000000000 }),
      bt(2, { entry_time: 1700000000000 + 50_000 }),
    ]
    const p = [pt(1, { entry_time: 1700000000000 + 45_000 })]
    const result = matchTrades(b, p, 60_000)
    expect(result.matched).toHaveLength(1)
    expect(result.matched[0].backtestTrade.id).toBe(2)
    expect(result.matched[0].paperTrade.id).toBe(1)
    expect(result.unmatchedBacktest).toHaveLength(1)
    expect(result.unmatchedBacktest[0].id).toBe(1)
    expect(result.unmatchedPaper).toHaveLength(0)
  })

  it('2.9 empty inputs produce no matches and no errors', () => {
    expect(matchTrades([], [])).toEqual({ matched: [], unmatchedBacktest: [], unmatchedPaper: [] })

    const b = [bt(1)]
    const r1 = matchTrades(b, [])
    expect(r1.matched).toHaveLength(0)
    expect(r1.unmatchedBacktest).toHaveLength(1)
    expect(r1.unmatchedPaper).toHaveLength(0)

    const p = [pt(1)]
    const r2 = matchTrades([], p)
    expect(r2.matched).toHaveLength(0)
    expect(r2.unmatchedBacktest).toHaveLength(0)
    expect(r2.unmatchedPaper).toHaveLength(1)
  })

  it('normalizes mixed time units (seconds vs ms vs ISO) before comparing', () => {
    const b = [bt(1, { entry_time: 1700000000 })] // seconds
    const p = [pt(1, { entry_time: '2023-11-14T22:13:20.000Z' })] // ISO, same instant as 1700000000s
    const result = matchTrades(b, p)
    expect(result.matched).toHaveLength(1)
  })

  it('computes per-field deltas for a matched pair', () => {
    const b = [bt(1)]
    const p = [pt(1)]
    const result = matchTrades(b, p)
    const { deltas } = result.matched[0]
    expect(deltas.entry_price).toBeCloseTo(10, 5) // paper 50010 - backtest 50000
    expect(deltas.pnl_net).toBeCloseTo(-5, 5) // paper 95 - backtest 100
    expect(deltas.exit_reason_mismatch).toBe(false)
  })

  it('flags exit_reason mismatch in deltas', () => {
    const b = [bt(1, { exit_reason: 'take_profit' })]
    const p = [pt(1, { exit_reason: 'stop_loss' })]
    const result = matchTrades(b, p)
    expect(result.matched[0].deltas.exit_reason_mismatch).toBe(true)
  })

  it('performs no I/O and is a pure function of its inputs (no Date.now leakage)', () => {
    // Sanity: calling with far-future/far-past fixed timestamps must not depend on
    // the real current time.
    const b = [bt(1, { entry_time: 1000000 })]
    const p = [pt(1, { entry_time: 1000000 })]
    const result = matchTrades(b, p)
    expect(result.matched).toHaveLength(1)
  })
})

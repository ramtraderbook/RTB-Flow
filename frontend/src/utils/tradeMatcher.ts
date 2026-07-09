/**
 * tradeMatcher.js — Pure, deterministic backtest-vs-paper trade matcher.
 *
 * No I/O, no wall-clock reads (Date.now()), no randomness. Given the same two
 * trade arrays it always returns the same pairing (project fidelity/determinism
 * law, CLAUDE.md). See design ADR-D2/D4 (sdd/backtest-paper-comparator).
 *
 * Match key: direction + entry_time proximity (within toleranceMs). Strategy
 * matching is enforced by the caller at picker level (paper trades carry no
 * per-trade strategy_name — see design Q4), not by this module.
 */

export const MATCH_TOLERANCE_MS = 60_000

/** A trade record (from backtest or paper). Keys are largely dynamic. */
export interface Trade {
  id?: number
  direction?: string | null
  entry_time?: number | string | null
  exit_time?: number | string | null
  entry_price?: number | string | null
  exit_price?: number | string | null
  pnl_net?: number | string | null
  pnl_pct?: number | string | null
  duration_seconds?: number | string | null
  convergence_score?: number | string | null
  exit_reason?: string | null
  market_mode?: string | null
  [key: string]: unknown
}

/** A trade augmented with its parsed epoch-ms entry time. */
interface NormalizedTrade extends Trade {
  _epoch: number
}

/** Per-field deltas computed for a matched (backtest, paper) pair. */
export interface TradeDeltas {
  entry_price: number | null
  exit_price: number | null
  entry_time_ms: number
  exit_time_ms: number
  pnl_net: number | null
  pnl_pct: number | null
  duration_seconds: number | null
  convergence_score: number | null
  exit_reason_mismatch: boolean
  market_mode_mismatch: boolean
}

export interface MatchedPair {
  backtestTrade: Trade
  paperTrade: Trade
  deltas: TradeDeltas
}

export interface MatchResult {
  matched: MatchedPair[]
  unmatchedBacktest: Trade[]
  unmatchedPaper: Trade[]
}

/**
 * Normalize a timestamp value (ms number, seconds number, or ISO string) to
 * epoch milliseconds. Returns NaN for null/undefined/unparseable input.
 */
export function toEpochMs(value: number | string | null | undefined): number {
  if (value === null || value === undefined) return NaN
  if (typeof value === 'number') {
    if (Number.isNaN(value)) return NaN
    // Heuristic: unix-seconds timestamps for any realistic trading date are well
    // below 1e12 (Sat Sep 09 2001 in ms); ms timestamps for realistic dates are
    // well above it. This threshold separates the two unambiguously for any date
    // after 2001.
    return Math.abs(value) < 1e12 ? value * 1000 : value
  }
  const parsed = Date.parse(value)
  return Number.isNaN(parsed) ? NaN : parsed
}

function normalize(trade: Trade): NormalizedTrade {
  return { ...trade, _epoch: toEpochMs(trade.entry_time) }
}

function stableSort(trades: NormalizedTrade[]): NormalizedTrade[] {
  return [...trades].sort((a, b) => {
    if (a._epoch !== b._epoch) return a._epoch - b._epoch
    const aId = a.id ?? 0
    const bId = b.id ?? 0
    return aId - bId
  })
}

function numDelta(a: unknown, b: unknown): number | null {
  const an = Number(a)
  const bn = Number(b)
  if (Number.isNaN(an) || Number.isNaN(bn)) return null
  return bn - an
}

function computeDeltas(backtestTrade: Trade, paperTrade: Trade): TradeDeltas {
  return {
    entry_price: numDelta(backtestTrade.entry_price, paperTrade.entry_price),
    exit_price: numDelta(backtestTrade.exit_price, paperTrade.exit_price),
    entry_time_ms: toEpochMs(paperTrade.entry_time) - toEpochMs(backtestTrade.entry_time),
    exit_time_ms: toEpochMs(paperTrade.exit_time) - toEpochMs(backtestTrade.exit_time),
    pnl_net: numDelta(backtestTrade.pnl_net, paperTrade.pnl_net),
    pnl_pct: numDelta(backtestTrade.pnl_pct, paperTrade.pnl_pct),
    duration_seconds: numDelta(backtestTrade.duration_seconds, paperTrade.duration_seconds),
    convergence_score: numDelta(backtestTrade.convergence_score, paperTrade.convergence_score),
    exit_reason_mismatch: (backtestTrade.exit_reason || null) !== (paperTrade.exit_reason || null),
    market_mode_mismatch: (backtestTrade.market_mode || null) !== (paperTrade.market_mode || null),
  }
}

/**
 * Match backtest trades against paper trades.
 *
 * @param backtestTrades
 * @param paperTrades
 * @param toleranceMs
 */
export function matchTrades(
  backtestTrades: Trade[] = [],
  paperTrades: Trade[] = [],
  toleranceMs: number = MATCH_TOLERANCE_MS,
): MatchResult {
  const btNorm = stableSort((backtestTrades || []).map(normalize))
  const ptNorm = stableSort((paperTrades || []).map(normalize))

  // Build every viable (backtest, paper) candidate pair within tolerance and
  // matching direction, then assign greedily starting from the globally
  // closest pair (smallest |Δt|) instead of iterating backtest trades in
  // temporal order. Iterating by backtest order lets an earlier backtest
  // trade "steal" a paper trade that is objectively closer to a later
  // backtest trade (see test 2.10, JD R3 FIX 2) — global-nearest-first avoids
  // that by only ever consuming a pair once both sides are still free.
  const candidates: Array<{ b: NormalizedTrade; p: NormalizedTrade; delta: number }> = []
  for (const b of btNorm) {
    if (Number.isNaN(b._epoch)) continue
    for (const p of ptNorm) {
      if (Number.isNaN(p._epoch)) continue
      if ((b.direction || '').toUpperCase() !== (p.direction || '').toUpperCase()) continue

      const delta = Math.abs(p._epoch - b._epoch)
      if (delta > toleranceMs) continue

      candidates.push({ b, p, delta })
    }
  }

  // Deterministic ordering: smallest delta first; ties broken by backtest
  // epoch/id, then paper epoch/id, so repeated runs on the same input always
  // produce the same assignment.
  candidates.sort((x, y) => {
    if (x.delta !== y.delta) return x.delta - y.delta
    if (x.b._epoch !== y.b._epoch) return x.b._epoch - y.b._epoch
    const xbId = x.b.id ?? 0
    const ybId = y.b.id ?? 0
    if (xbId !== ybId) return xbId - ybId
    if (x.p._epoch !== y.p._epoch) return x.p._epoch - y.p._epoch
    const xpId = x.p.id ?? 0
    const ypId = y.p.id ?? 0
    return xpId - ypId
  })

  const usedPaper = new Set<NormalizedTrade>()
  const usedBacktest = new Set<NormalizedTrade>()
  const rawMatches: Array<{ b: NormalizedTrade; p: NormalizedTrade }> = []

  for (const { b, p } of candidates) {
    if (usedBacktest.has(b) || usedPaper.has(p)) continue
    usedBacktest.add(b)
    usedPaper.add(p)
    rawMatches.push({ b, p })
  }

  // Preserve chronological order of backtest trades in the matched output
  // (candidate order above was delta-sorted for assignment, not for display).
  rawMatches.sort((x, y) => btNorm.indexOf(x.b) - btNorm.indexOf(y.b))

  const matched = rawMatches.map(({ b, p }) => {
    const backtestTrade = stripEpoch(b)
    const paperTrade = stripEpoch(p)
    return { backtestTrade, paperTrade, deltas: computeDeltas(backtestTrade, paperTrade) }
  })

  const unmatchedBacktest = btNorm.filter((b) => !usedBacktest.has(b)).map(stripEpoch)
  const unmatchedPaper = ptNorm.filter((p) => !usedPaper.has(p)).map(stripEpoch)

  return { matched, unmatchedBacktest, unmatchedPaper }
}

function stripEpoch(trade: NormalizedTrade): Trade {
  const { _epoch, ...rest } = trade
  return rest
}

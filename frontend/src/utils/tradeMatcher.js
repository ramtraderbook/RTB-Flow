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

/**
 * Normalize a timestamp value (ms number, seconds number, or ISO string) to
 * epoch milliseconds. Returns NaN for null/undefined/unparseable input.
 */
export function toEpochMs(value) {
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

function normalize(trade) {
  return { ...trade, _epoch: toEpochMs(trade.entry_time) }
}

function stableSort(trades) {
  return [...trades].sort((a, b) => {
    if (a._epoch !== b._epoch) return a._epoch - b._epoch
    const aId = a.id ?? 0
    const bId = b.id ?? 0
    return aId - bId
  })
}

function numDelta(a, b) {
  const an = Number(a)
  const bn = Number(b)
  if (Number.isNaN(an) || Number.isNaN(bn)) return null
  return bn - an
}

function computeDeltas(backtestTrade, paperTrade) {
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
 * @param {Array} backtestTrades
 * @param {Array} paperTrades
 * @param {number} toleranceMs
 * @returns {{ matched: Array<{backtestTrade, paperTrade, deltas}>, unmatchedBacktest: Array, unmatchedPaper: Array }}
 */
export function matchTrades(backtestTrades = [], paperTrades = [], toleranceMs = MATCH_TOLERANCE_MS) {
  const btNorm = stableSort((backtestTrades || []).map(normalize))
  const ptNorm = stableSort((paperTrades || []).map(normalize))

  const usedPaper = new Set()
  const usedBacktest = new Set()
  const matched = []

  for (const b of btNorm) {
    let best = null
    let bestDelta = Infinity

    for (const p of ptNorm) {
      if (usedPaper.has(p)) continue
      if ((b.direction || '').toUpperCase() !== (p.direction || '').toUpperCase()) continue
      if (Number.isNaN(b._epoch) || Number.isNaN(p._epoch)) continue

      const delta = Math.abs(p._epoch - b._epoch)
      if (delta > toleranceMs) continue

      if (
        best === null ||
        delta < bestDelta ||
        (delta === bestDelta && (p._epoch < best._epoch || (p._epoch === best._epoch && (p.id ?? 0) < (best.id ?? 0))))
      ) {
        best = p
        bestDelta = delta
      }
    }

    if (best !== null) {
      usedPaper.add(best)
      usedBacktest.add(b)
      const backtestTrade = stripEpoch(b)
      const paperTrade = stripEpoch(best)
      matched.push({ backtestTrade, paperTrade, deltas: computeDeltas(backtestTrade, paperTrade) })
    }
  }

  const unmatchedBacktest = btNorm.filter((b) => !usedBacktest.has(b)).map(stripEpoch)
  const unmatchedPaper = ptNorm.filter((p) => !usedPaper.has(p)).map(stripEpoch)

  return { matched, unmatchedBacktest, unmatchedPaper }
}

function stripEpoch(trade) {
  const { _epoch, ...rest } = trade
  return rest
}

import { formatNumber } from './format'

// ── Shared infinite-metric handling (FIX B1 / FIX 1b) ──────────────────────────
// profit_factor / sortino are legitimately unbounded for a zero-loss / zero-downside
// strategy — that is the BEST case. The API sanitizes the real float('inf') to a
// large finite SENTINEL (>= 1e12) so the JSON stays valid and sortable (see
// generator_routes.py _sanitize_inf_metrics). Treat any non-finite value OR any value
// at/above this threshold as "∞": render the glyph and color it top-tier green —
// never fall through to the RED "missing/worst" branch. Extracted into one module so
// ResultsTable, DetailPanel and the LLM panels share identical logic.

export const INF_METRIC_THRESHOLD = 1e11
export const TOP_TIER_GREEN = '#4ade80'
const AMBER = '#fbbf24'
const RED = '#f87171'
const GREY = '#6b7280'

export const isInfMetric = (v: any): boolean =>
  typeof v === 'number' && (!Number.isFinite(v) || Math.abs(v) >= INF_METRIC_THRESHOLD)

// Ratio cell text: ∞ (or -∞) for an infinite metric, — for null, else the number.
export const fmtRatio = (v: any, d = 2): string =>
  v == null ? '—' : isInfMetric(v) ? (v < 0 ? '-∞' : '∞') : formatNumber(v, d)

// Semantic color for a profit-factor / sortino-like ratio: +∞ → top-tier green,
// -∞ → red, null → grey (missing), else finite thresholds (>=1.5 green, >=1.0 amber).
export const pfColor = (v: any): string =>
  v == null
    ? GREY
    : isInfMetric(v)
      ? v < 0
        ? RED
        : TOP_TIER_GREEN
      : v >= 1.5
        ? TOP_TIER_GREEN
        : v >= 1.0
          ? AMBER
          : RED

// ── Shared LIQUIDATED (B4 wipeout) flag reader (FIX 1c) ─────────────────────────
// The `liquidated` flag reaches a row via the fitness_json blob — a parsed dict in
// the detail endpoint, a raw JSON string in the run-list endpoint — or, if ever
// threaded as a column, at the top level. Read it from wherever it landed so a wiped
// out run is distinguishable from a merely-bad drawdown, for BOTH data shapes.
export const isLiquidated = (s: any): boolean => {
  if (s?.liquidated === true) return true
  const fj = s?.fitness_json
  if (fj && typeof fj === 'object') return fj.liquidated === true
  if (typeof fj === 'string' && fj) {
    try {
      return JSON.parse(fj)?.liquidated === true
    } catch {
      return false
    }
  }
  return false
}

/**
 * exportNautilus.js — Client-side export helpers for Nautilus backtest results.
 *
 * CSV values are RAW numerics (no European formatting).
 * UI display formatting lives in formatNumber.ts.
 */

/** A single backtest trade row (dynamic keys keyed by TRADE_COLUMNS). */
export type TradeRow = Record<string, string | number | boolean | null | undefined>

/** Ordered column list matching trades.json schema. */
export const TRADE_COLUMNS = [
  'id',
  'strategy_name',
  'direction',
  'entry_time',
  'entry_price',
  'exit_time',
  'exit_price',
  'exit_reason',
  'pnl_gross',
  'pnl_net',
  'pnl_pct',
  'duration_seconds',
  'max_favorable',
  'max_adverse',
  'convergence_score',
  'market_mode',
  'position_size_usdt',
  'leverage',
  'is_partial',
]

/**
 * Escape a single CSV cell value.
 * - null/undefined → empty string
 * - Strings containing commas, quotes, or newlines are wrapped in double-quotes
 *   with internal double-quotes doubled.
 * - Numbers and booleans are stringified as-is (raw, no locale formatting).
 */
function escapeCell(value: unknown): string {
  if (value === null || value === undefined) return ''
  const str = String(value)
  if (str.includes(',') || str.includes('"') || str.includes('\n') || str.includes('\r')) {
    return '"' + str.replace(/"/g, '""') + '"'
  }
  return str
}

/**
 * Serialize a trades array to CSV.
 *
 * @param trades - Array of trade objects.
 * @returns CSV string with CRLF line endings (header + one row per trade).
 */
export function tradesToCsv(trades: TradeRow[] = []): string {
  const header = TRADE_COLUMNS.join(',')
  const rows = trades.map((t) =>
    TRADE_COLUMNS.map((col) => escapeCell(t[col])).join(',')
  )
  return [header, ...rows].join('\r\n')
}

/**
 * Serialize a metrics object to pretty-printed JSON.
 */
export function metricsToJson(metrics: Record<string, unknown> = {}): string {
  return JSON.stringify(metrics, null, 2)
}

/**
 * Trigger a browser file download via a Blob URL.
 *
 * @param filename - Suggested filename (e.g. "trades.csv").
 * @param content  - File contents as a string.
 * @param mime     - MIME type (e.g. "text/csv" or "application/json").
 */
export function downloadBlob(filename: string, content: string, mime: string): void {
  const blob = new Blob([content], { type: mime })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

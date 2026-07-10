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
 * Provenance columns appended to a tagged export so a SCREENING (Cribado) CSV can
 * never be mistaken, once separated from the UI, for a real profitable run.
 */
export interface TradesCsvMeta {
  result_class?: string
  execution_mode?: string
}

/**
 * Serialize a trades array to CSV.
 *
 * @param trades - Array of trade objects.
 * @param meta   - Optional provenance (result_class, execution_mode). When given,
 *   two trailing columns are appended so the trust level travels with the file.
 *   Omitting it preserves the exact legacy schema (TRADE_COLUMNS only).
 * @returns CSV string with CRLF line endings (header + one row per trade).
 */
export function tradesToCsv(trades: TradeRow[] = [], meta?: TradesCsvMeta): string {
  const columns = meta ? [...TRADE_COLUMNS, 'result_class', 'execution_mode'] : TRADE_COLUMNS
  const header = columns.join(',')
  const rows = trades.map((t) => {
    const cells = TRADE_COLUMNS.map((col) => escapeCell(t[col]))
    if (meta) {
      cells.push(escapeCell(meta.result_class), escapeCell(meta.execution_mode))
    }
    return cells.join(',')
  })
  return [header, ...rows].join('\r\n')
}

/**
 * Filename for a trades CSV export. A SCREENING run is prefixed so its file is
 * visibly untrustworthy at a glance in the download list (FIX-2 / B-003).
 */
export function tradesCsvFilename(strategy: string | undefined, resultClass?: string): string {
  const prefix = resultClass === 'SCREENING' ? 'SCREENING_' : ''
  return `${prefix}${strategy || 'backtest'}_trades.csv`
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

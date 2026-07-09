/**
 * Format a number using Latin/European locale (. for thousands, , for decimals).
 * Uses es-AR: groups thousands from 4 digits (1.234,50), matching the project's
 * numeric-format contract. es-ES would NOT group under 5 digits (1234,50).
 */
type Numeric = number | string | null | undefined

export function formatNumber(value: Numeric, decimals = 2): string {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  return Number(value).toLocaleString('es-AR', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })
}

export function formatBTC(value: Numeric): string {
  return formatNumber(value, 4) + ' BTC'
}

export function formatUSD(value: Numeric): string {
  return '$' + formatNumber(value, 2)
}

export function formatPercent(value: Numeric): string {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  const prefix = Number(value) >= 0 ? '+' : ''
  return prefix + formatNumber(value, 4) + '%'
}

export function formatPercent2(value: Numeric): string {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  const prefix = Number(value) >= 0 ? '+' : ''
  return prefix + formatNumber(value, 2) + '%'
}

/**
 * Adaptive quantity format for tight grids (DOM, Delta, CVD).
 * >=1000 → K notation with 1 decimal; >=100 → 1 decimal; else 2 decimals.
 * Uses European locale.
 */
export function formatQty(value: Numeric): string {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  const n = Number(value)
  const abs = Math.abs(n)
  if (abs >= 1000) return formatNumber(n / 1000, 1) + 'K'
  if (abs >= 100) return formatNumber(n, 1)
  return formatNumber(n, 2)
}

/**
 * Signed number with European locale: +1.234,56 / -1.234,56
 */
export function formatSigned(value: Numeric, decimals = 2): string {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  const sign = Number(value) > 0 ? '+' : ''
  return `${sign}${formatNumber(value, decimals)}`
}

/**
 * Price level with European thousands separator, no decimals.
 * Used in DOM footprint grid for compact price display.
 */
export function formatPriceLevel(value: Numeric): string {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  return Number(value).toLocaleString('es-AR', { maximumFractionDigits: 0 })
}

export function formatTime(timestamp: number | string | null | undefined): string {
  if (!timestamp) return '—'
  const d = new Date(timestamp)
  return d.toUTCString().slice(17, 25) // HH:MM:SS
}

export function formatTimeMs(timestamp: number | string | null | undefined): string {
  if (!timestamp) return '—'
  const d = new Date(timestamp)
  const hh = String(d.getUTCHours()).padStart(2, '0')
  const mm = String(d.getUTCMinutes()).padStart(2, '0')
  const ss = String(d.getUTCSeconds()).padStart(2, '0')
  return `${hh}:${mm}:${ss}`
}

/**
 * Relative age from an epoch-ms timestamp to now (e.g. "3m ago", "5d ago").
 * Used to distinguish a fresh diagnostic snapshot from a stale one — an
 * operator must be able to tell a 5-minute-old refusal from a 5-day-old one
 * at a glance, not just from an absolute clock time.
 */
export function formatRelativeAge(timestampMs: number | null | undefined): string {
  if (!timestampMs && timestampMs !== 0) return '—'
  const diffMs = Date.now() - Number(timestampMs)
  if (isNaN(diffMs)) return '—'
  if (diffMs < 0) return 'just now'
  const sec = Math.floor(diffMs / 1000)
  if (sec < 60) return `${sec}s ago`
  const min = Math.floor(sec / 60)
  if (min < 60) return `${min}m ago`
  const hr = Math.floor(min / 60)
  if (hr < 24) return `${hr}h ago`
  const days = Math.floor(hr / 24)
  return `${days}d ago`
}

/**
 * Format a number using Latin/European locale (. for thousands, , for decimals).
 * Uses es-AR: groups thousands from 4 digits (1.234,50), matching the project's
 * numeric-format contract. es-ES would NOT group under 5 digits (1234,50).
 */
export function formatNumber(value, decimals = 2) {
  if (value === null || value === undefined || isNaN(value)) return '—'
  return Number(value).toLocaleString('es-AR', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })
}

export function formatBTC(value) {
  return formatNumber(value, 4) + ' BTC'
}

export function formatUSD(value) {
  return '$' + formatNumber(value, 2)
}

export function formatPercent(value) {
  if (value === null || value === undefined || isNaN(value)) return '—'
  const prefix = value >= 0 ? '+' : ''
  return prefix + formatNumber(value, 4) + '%'
}

export function formatPercent2(value) {
  if (value === null || value === undefined || isNaN(value)) return '—'
  const prefix = value >= 0 ? '+' : ''
  return prefix + formatNumber(value, 2) + '%'
}

/**
 * Adaptive quantity format for tight grids (DOM, Delta, CVD).
 * >=1000 → K notation with 1 decimal; >=100 → 1 decimal; else 2 decimals.
 * Uses European locale.
 */
export function formatQty(value) {
  if (value === null || value === undefined || isNaN(value)) return '—'
  const n = Number(value)
  const abs = Math.abs(n)
  if (abs >= 1000) return formatNumber(n / 1000, 1) + 'K'
  if (abs >= 100) return formatNumber(n, 1)
  return formatNumber(n, 2)
}

/**
 * Signed number with European locale: +1.234,56 / -1.234,56
 */
export function formatSigned(value, decimals = 2) {
  if (value === null || value === undefined || isNaN(value)) return '—'
  const sign = Number(value) > 0 ? '+' : ''
  return `${sign}${formatNumber(value, decimals)}`
}

/**
 * Price level with European thousands separator, no decimals.
 * Used in DOM footprint grid for compact price display.
 */
export function formatPriceLevel(value) {
  if (value === null || value === undefined || isNaN(value)) return '—'
  return Number(value).toLocaleString('es-AR', { maximumFractionDigits: 0 })
}

export function formatTime(timestamp) {
  if (!timestamp) return '—'
  const d = new Date(timestamp)
  return d.toUTCString().slice(17, 25) // HH:MM:SS
}

export function formatTimeMs(timestamp) {
  if (!timestamp) return '—'
  const d = new Date(timestamp)
  const hh = String(d.getUTCHours()).padStart(2, '0')
  const mm = String(d.getUTCMinutes()).padStart(2, '0')
  const ss = String(d.getUTCSeconds()).padStart(2, '0')
  return `${hh}:${mm}:${ss}`
}

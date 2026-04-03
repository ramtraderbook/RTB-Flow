/**
 * Format a number using European locale (. for thousands, , for decimals)
 */
export function formatNumber(value, decimals = 2) {
  if (value === null || value === undefined || isNaN(value)) return '—'
  return Number(value).toLocaleString('es-ES', {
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

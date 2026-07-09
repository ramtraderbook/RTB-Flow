/**
 * formatNumber.js — Utilidades de formato numérico para datos de trading.
 * Formato latino (europeo): punto miles, coma decimal (es-AR).
 */

type Numeric = number | string | null | undefined

export function formatNumber(value: Numeric, decimals = 2): string {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  return Number(value).toLocaleString('es-AR', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })
}

/**
 * Precio en USD: $95.432,50
 */
export function formatPrice(value: Numeric): string {
  if (value == null || Number.isNaN(Number(value))) return '—'
  return '$' + formatNumber(value, 2)
}

/**
 * PnL neto con signo: +1.234,56 / -1.234,56
 */
export function formatPnl(value: Numeric): string {
  if (value == null || Number.isNaN(Number(value))) return '—'
  const sign = Number(value) >= 0 ? '+' : ''
  return `${sign}${formatNumber(value, 2)}`
}

/**
 * Porcentaje con signo: +1,23% / -1,23%
 */
export function formatPct(value: Numeric): string {
  if (value == null || Number.isNaN(Number(value))) return '—'
  const sign = Number(value) >= 0 ? '+' : ''
  return `${sign}${formatNumber(value, 2)}%`
}

/**
 * Porcentaje a partir de una FRACCIÓN (escala 0-1, no 0-100) con signo:
 * formatFractionPct(-0.55) → "-55,00%".
 * Usar para campos backend que son fracciones (ej: decay_pct, retention_pct,
 * degradation_pct) — NUNCA para campos que ya vienen en escala porcentual
 * (ej: total_pnl_pct, win_rate, max_drawdown_pct), esos usan formatPct.
 */
export function formatFractionPct(value: Numeric): string {
  if (value == null || Number.isNaN(Number(value))) return '—'
  return formatPct(Number(value) * 100)
}

/**
 * Timestamp ISO o ms → fecha-hora local compacta: 12/03/2026 14:32:18
 */
export function formatTimestamp(value: number | string | null | undefined): string {
  if (!value) return '—'
  const d = typeof value === 'number' ? new Date(value) : new Date(value)
  if (isNaN(d.getTime())) return '—'
  return new Intl.DateTimeFormat('es-AR', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(d)
}

/**
 * Duración en segundos → string legible: 1h 23m / 45m 12s / 30s
 */
export function formatDuration(seconds: Numeric): string {
  if (seconds == null || Number.isNaN(Number(seconds))) return '—'
  const s = Math.round(Number(seconds))
  if (s >= 3600) {
    const h = Math.floor(s / 3600)
    const m = Math.floor((s % 3600) / 60)
    const rem = s % 60
    return `${h}h ${m}m ${rem}s`
  }
  if (s >= 60) {
    const m = Math.floor(s / 60)
    const rem = s % 60
    return `${m}m ${rem}s`
  }
  return `${s}s`
}

/**
 * numericGuards — shared numeric validation/clamp helpers for form inputs
 * that feed config directly into the backtester (Nautilus screening terminal
 * guards, JD Round 3 B-1).
 */

/**
 * Clamps a number to a minimum (and optional maximum), treating any
 * non-finite input (NaN, Infinity, -Infinity) as "below min".
 *
 * @param {number} value
 * @param {{min?: number, max?: number}} [opts]
 * @returns {number}
 */
export function clampPositive(value, { min = 0.0001, max = Infinity } = {}) {
  if (!Number.isFinite(value)) return min
  if (value < min) return min
  if (value > max) return max
  return value
}

/**
 * Validates the numeric run parameters before allowing the RUN button to
 * fire. Empty/NaN fields must never reach `JSON.stringify` as `null`.
 *
 * @param {{capital: string, leverage: string, slippagePct: string, feesPct: string}} params
 * @returns {boolean}
 */
export function numericParamsValid({ capital, leverage, slippagePct, feesPct }) {
  const c = parseFloat(capital)
  const l = parseFloat(leverage)
  const s = parseFloat(slippagePct)
  const f = parseFloat(feesPct)
  return (
    Number.isFinite(c) && c > 0 &&
    Number.isFinite(l) && l >= 1 &&
    Number.isFinite(s) && s >= 0 &&
    Number.isFinite(f) && f >= 0
  )
}

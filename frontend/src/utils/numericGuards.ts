/**
 * numericGuards — shared numeric validation/clamp helpers for form inputs
 * that feed config directly into the backtester (Nautilus screening terminal
 * guards, JD Round 3 B-1).
 */

/**
 * Clamps a number to a minimum (and optional maximum), treating any
 * non-finite input (NaN, Infinity, -Infinity) as "below min".
 */
export function clampPositive(
  value: number,
  { min = 0.0001, max = Infinity }: { min?: number; max?: number } = {},
): number {
  if (!Number.isFinite(value)) return min
  if (value < min) return min
  if (value > max) return max
  return value
}

/**
 * Validates the numeric run parameters before allowing the RUN button to
 * fire. Empty/NaN fields must never reach `JSON.stringify` as `null`.
 */
export function numericParamsValid({
  capital,
  leverage,
  slippagePct,
  feesPct,
}: {
  capital: string
  leverage: string
  slippagePct: string
  feesPct: string
}): boolean {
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

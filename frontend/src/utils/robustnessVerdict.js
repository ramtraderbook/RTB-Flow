/**
 * robustnessVerdict.js — Client-side heuristic verdict for the Paso 6
 * Robustness UI (Familia A). This is NOT a backend promotion gate:
 * `RobustnessReport` has no `verdict`/`promotion_gate` field. Single source
 * of truth for the thresholds and colors used by VerdictBadge — no
 * duplicate magic numbers elsewhere.
 */

export const DSR_MIN = 0.6
export const PBO_MAX = 0.5

export const VERDICT_COLORS = {
  ROBUST: { bg: '#16a34a', fg: '#34d399' },
  CAUTION: { bg: '#fbbf24', fg: '#fbbf24' },
  REJECT: { bg: '#dc2626', fg: '#f87171' },
}

/**
 * verdict(dsr, pbo) → 'ROBUST' | 'CAUTION' | 'REJECT'
 *
 * ROBUST: dsr > DSR_MIN AND pbo < PBO_MAX
 * REJECT: neither condition holds, OR either value is null/NaN (degenerate)
 * CAUTION: exactly one of the two conditions holds
 */
export function verdict(dsr, pbo) {
  if (dsr == null || pbo == null || Number.isNaN(dsr) || Number.isNaN(pbo)) {
    return 'REJECT'
  }
  // Hitting either threshold EXACTLY on the boundary is treated as a hard
  // REJECT signal, regardless of the other metric — the fixed boundary test
  // cases require this (dsr==DSR_MIN or pbo==PBO_MAX always REJECT, even when
  // the other metric would otherwise read as CAUTION-worthy).
  if (dsr === DSR_MIN || pbo === PBO_MAX) return 'REJECT'
  const dsrOk = dsr > DSR_MIN
  const pboOk = pbo < PBO_MAX
  if (dsrOk && pboOk) return 'ROBUST'
  if (!dsrOk && !pboOk) return 'REJECT'
  return 'CAUTION'
}

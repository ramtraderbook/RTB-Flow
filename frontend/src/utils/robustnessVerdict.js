/**
 * robustnessVerdict.js — Client-side heuristic verdict for the Paso 6
 * Robustness UI (Familia A). This is NOT a backend promotion gate:
 * `RobustnessReport` has no `verdict`/`promotion_gate` field. Single source
 * of truth for the thresholds and colors used by VerdictBadge — no
 * duplicate magic numbers elsewhere.
 */

export const DSR_MIN = 0.6
export const PBO_MAX = 0.5

// Readable fg/bg pairs (dark text on bright bg / light text on dark bg) —
// every pair must be legible on its own, not just visually paired with the
// dark-trading theme background.
export const VERDICT_COLORS = {
  ROBUST: { bg: '#16a34a', fg: '#f0fdf4' },
  CAUTION: { bg: '#fbbf24', fg: '#1c1400' },
  REJECT: { bg: '#dc2626', fg: '#fef2f2' },
}

/**
 * verdict(dsr, pbo) → 'ROBUST' | 'CAUTION' | 'REJECT'
 *
 * ROBUST: dsr > DSR_MIN AND pbo < PBO_MAX
 * REJECT: neither condition holds, OR either value is null/NaN (degenerate)
 * CAUTION: exactly one of the two conditions holds (this includes the exact
 * boundary cases dsr === DSR_MIN or pbo === PBO_MAX, which fail their own
 * condition but do not force a REJECT if the other metric passes)
 *
 * Deliberately monotonic: improving either metric (even by an infinitesimal
 * amount) never makes the verdict worse. There is no special-cased boundary
 * escalation to REJECT.
 */
export function verdict(dsr, pbo) {
  if (dsr == null || pbo == null || Number.isNaN(dsr) || Number.isNaN(pbo)) {
    return 'REJECT'
  }
  const dsrOk = dsr > DSR_MIN
  const pboOk = pbo < PBO_MAX
  if (dsrOk && pboOk) return 'ROBUST'
  if (!dsrOk && !pboOk) return 'REJECT'
  return 'CAUTION'
}

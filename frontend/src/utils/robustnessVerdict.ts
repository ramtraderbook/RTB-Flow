/**
 * robustnessVerdict.js — Client-side heuristic verdict for the Paso 6
 * Robustness UI (Familia A). This is NOT a backend promotion gate:
 * `RobustnessReport` has no `verdict`/`promotion_gate` field. Single source
 * of truth for the thresholds and colors used by VerdictBadge — no
 * duplicate magic numbers elsewhere.
 */

export const DSR_MIN = 0.6
export const PBO_MAX = 0.5

export interface VerdictColor {
  bg: string
  fg: string
}

export type Verdict = 'ROBUST' | 'CAUTION' | 'REJECT' | 'INSUFFICIENT'

// Readable fg/bg pairs (dark text on bright bg / light text on dark bg) —
// every pair must be legible on its own, not just visually paired with the
// dark-trading theme background.
export const VERDICT_COLORS: Record<string, VerdictColor> = {
  ROBUST: { bg: '#16a34a', fg: '#f0fdf4' },
  CAUTION: { bg: '#fbbf24', fg: '#1c1400' },
  REJECT: { bg: '#dc2626', fg: '#fef2f2' },
  // C2 (judgment-day round 2): neutral gray, deliberately NOT red — this is
  // "can't tell" (n_trades<3, DSR/PBO undefined), not "failed the overfit
  // test". Reusing REJECT's red here would misread insufficient data as a
  // rejected strategy.
  INSUFFICIENT: { bg: '#4b5563', fg: '#f3f4f6' },
  // WFO/Scenario feed (Paso 6B/6C): `verdict` (WfoReport: PASS/WARNING/FAIL)
  // and `promotion_gate` (ScenarioReport: reuses ROBUST/CAUTION/REJECT above
  // + INCONCLUSIVE) are backend-computed and rendered VERBATIM — never
  // recomputed client-side. PASS/WARNING/FAIL reuse the same semantic
  // colors as ROBUST/CAUTION/REJECT (green/amber/red). INCONCLUSIVE is
  // "can't tell" (no trades / non-positive baseline / no scenarios),
  // deliberately neutral gray like INSUFFICIENT, NOT red.
  PASS: { bg: '#16a34a', fg: '#f0fdf4' },
  WARNING: { bg: '#fbbf24', fg: '#1c1400' },
  FAIL: { bg: '#dc2626', fg: '#fef2f2' },
  INCONCLUSIVE: { bg: '#4b5563', fg: '#f3f4f6' },
}

/**
 * verdict(dsr, pbo) → 'ROBUST' | 'CAUTION' | 'REJECT' | 'INSUFFICIENT'
 *
 * ROBUST: dsr > DSR_MIN AND pbo < PBO_MAX
 * INSUFFICIENT: either value is null/NaN (degenerate — e.g. n_trades<3) —
 * this is "we can't tell", never a REJECT. A REJECT badge implies the
 * strategy failed the overfit test; insufficient data has not been tested
 * at all.
 * REJECT: both real conditions genuinely fail (dsr/pbo are actual numbers)
 * CAUTION: exactly one of the two conditions holds (this includes the exact
 * boundary cases dsr === DSR_MIN or pbo === PBO_MAX, which fail their own
 * condition but do not force a REJECT if the other metric passes)
 *
 * Deliberately monotonic: improving either metric (even by an infinitesimal
 * amount) never makes the verdict worse. There is no special-cased boundary
 * escalation to REJECT.
 */
export function verdict(dsr: number | null | undefined, pbo: number | null | undefined): Verdict {
  if (dsr == null || pbo == null || Number.isNaN(dsr) || Number.isNaN(pbo)) {
    return 'INSUFFICIENT'
  }
  const dsrOk = dsr > DSR_MIN
  const pboOk = pbo < PBO_MAX
  if (dsrOk && pboOk) return 'ROBUST'
  if (!dsrOk && !pboOk) return 'REJECT'
  return 'CAUTION'
}

/**
 * robustnessVerdict.js — Client-side heuristic verdict for the Paso 6
 * Robustness UI (Familia A). This is NOT a backend promotion gate:
 * `RobustnessReport` has no `verdict`/`promotion_gate` field. Single source
 * of truth for the thresholds and colors used by VerdictBadge — no
 * duplicate magic numbers elsewhere.
 */

export const DSR_MIN = 0.6

// R2-2 (judgment-day round 2, miscalibrated threshold fix): 0.5 is the NULL
// CENTER of `stats/pbo.py`'s block-0-anchored IS->OOS degradation statistic
// (no systematic degradation) — it is NOT itself a "caution" cutoff. The
// previous `PBO_MAX = 0.5` downgraded ROBUST->CAUTION for ~half of
// statistically-neutral, DSR-passing strategies on pure coin-flip noise
// (smallest reachable trigger with 35 splits is 18/35 ≈ 0.514, barely above
// the null center). Empirically: a clearly-degrading series gives pbo≈0.69,
// a neutral/stationary one gives pbo≈0.51 — 0.65 sits clearly above the null
// center and separates the two. Only a value clearly indicating SYSTEMATIC
// degradation (pbo >= PBO_DEGRADATION_MAX) downgrades ROBUST->CAUTION; this
// remains downgrade-only and never forces REJECT on its own (see verdict()).
export const PBO_DEGRADATION_MAX = 0.65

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
 * G1 (CRITICAL, judgment-day) — DSR is the gate, PBO downgrades only:
 * `pbo.py`'s "PBO" is a single-config IS->OOS Sharpe degradation proxy, NOT
 * a Bailey CSCV probability (see stats/pbo.py docstring) — it must never be
 * a REQUIRED condition for ROBUST, and it must never force REJECT on its
 * own. DSR (a real deflated-Sharpe significance test) is the only gate:
 *
 * INSUFFICIENT: dsr is null/NaN (degenerate — e.g. n_trades<3) — this is
 * "we can't tell", never a REJECT. pbo being null/NaN no longer forces
 * INSUFFICIENT: DSR alone is the real signal.
 * REJECT: dsr <= DSR_MIN (fails the real gate), regardless of pbo.
 * CAUTION: dsr > DSR_MIN (passes the gate) but pbo indicates systematic
 * IS->OOS degradation (pbo >= PBO_DEGRADATION_MAX, clearly above the 0.5
 * null center — see the constant's doc comment) — a downgrade, never an
 * escalation to REJECT.
 * ROBUST: dsr > DSR_MIN AND (pbo is null/NaN OR pbo < PBO_DEGRADATION_MAX).
 *
 * Deliberately monotonic: improving dsr past the boundary never makes the
 * verdict worse; a degrading pbo can only demote ROBUST to CAUTION, never
 * force REJECT.
 */
export function verdict(dsr: number | null | undefined, pbo: number | null | undefined): Verdict {
  if (dsr == null || Number.isNaN(dsr)) {
    return 'INSUFFICIENT'
  }
  const dsrOk = dsr > DSR_MIN
  if (!dsrOk) return 'REJECT'
  const degraded = pbo != null && !Number.isNaN(pbo) && pbo >= PBO_DEGRADATION_MAX
  if (degraded) return 'CAUTION'
  return 'ROBUST'
}

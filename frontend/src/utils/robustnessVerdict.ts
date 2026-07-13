/**
 * robustnessVerdict.js — Client-side heuristic verdict for the Paso 6
 * Robustness UI (Familia A). This is NOT a backend promotion gate:
 * `RobustnessReport` has no `verdict`/`promotion_gate` field. Single source
 * of truth for the thresholds and colors used by VerdictBadge — no
 * duplicate magic numbers elsewhere.
 *
 * H4 (HIGH, fix R2, root fix) — PBO removed from the verdict entirely: no
 * enumeration scheme rescues a single-config PBO (proven empirically —
 * averaging over all anchor blocks re-pins it at 0.5, temporal walk-forward
 * has even higher variance std~0.34, the block-0 anchor used by
 * `stats/pbo.py` has std~0.16 and swings 0->1 depending on which block is
 * anchored). A trustworthy PBO fundamentally requires the optimizer's
 * multi-config trial matrix (Familia B / Bailey CSCV). DSR is now the SOLE
 * gate — PBO (`pbo_status: "single_config_diagnostic"`, see stats/pbo.py) is
 * displayed elsewhere (OverfitStatsCard) as a high-variance diagnostic only,
 * never consulted here.
 */

export const DSR_MIN = 0.6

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
 * verdict(dsr) → 'ROBUST' | 'REJECT' | 'INSUFFICIENT'
 *
 * H4 (HIGH, fix R2, root fix) — DSR is the SOLE gate; PBO is never
 * consulted here. `pbo.py`'s "PBO" is a single-config, HIGH-VARIANCE
 * diagnostic (`pbo_status: "single_config_diagnostic"`), not a Bailey CSCV
 * probability — no enumeration scheme makes it trustworthy enough to
 * influence a promotion decision (proven empirically this session, see
 * stats/pbo.py module docstring). It is displayed elsewhere
 * (OverfitStatsCard) purely as a diagnostic, never as a gate/downgrade
 * input.
 *
 * INSUFFICIENT: dsr is null/NaN (degenerate — e.g. n_trades<3) — this is
 * "we can't tell", never a REJECT.
 * REJECT: dsr <= DSR_MIN (fails the real gate).
 * ROBUST: dsr > DSR_MIN.
 *
 * The `pbo` parameter is accepted (and ignored) for call-site backward
 * compatibility — callers do not need to strip it out.
 */
export function verdict(
  dsr: number | null | undefined,
  _pbo?: number | null | undefined
): Verdict {
  if (dsr == null || Number.isNaN(dsr)) {
    return 'INSUFFICIENT'
  }
  return dsr > DSR_MIN ? 'ROBUST' : 'REJECT'
}

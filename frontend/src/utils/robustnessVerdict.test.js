import { describe, it, expect } from 'vitest'
import { verdict, DSR_MIN, PBO_DEGRADATION_MAX, VERDICT_COLORS } from './robustnessVerdict'

describe('robustnessVerdict — INSUFFICIENT vs REJECT (C2, judgment-day round 2)', () => {
  it('exports an INSUFFICIENT color distinct from REJECT (neutral, not red)', () => {
    expect(VERDICT_COLORS.INSUFFICIENT).toBeDefined()
    expect(VERDICT_COLORS.INSUFFICIENT.bg).not.toBe(VERDICT_COLORS.REJECT.bg)
    expect(VERDICT_COLORS.INSUFFICIENT.fg).not.toBe(VERDICT_COLORS.INSUFFICIENT.bg)
  })

  it('null dsr -> INSUFFICIENT, never REJECT', () => {
    expect(verdict(null, 0.4)).toBe('INSUFFICIENT')
    expect(verdict(null, 0.4)).not.toBe('REJECT')
  })

  it('NaN dsr -> INSUFFICIENT, never REJECT', () => {
    expect(verdict(NaN, 0.4)).toBe('INSUFFICIENT')
  })

  it('both null -> INSUFFICIENT', () => {
    expect(verdict(null, null)).toBe('INSUFFICIENT')
  })

  it('a real REJECT (dsr genuinely fails) still returns REJECT, not INSUFFICIENT', () => {
    expect(verdict(0.3, 0.9)).toBe('REJECT')
  })
})

// ── G1 (CRITICAL, judgment-day) — PBO is no longer a required ROBUST gate ──
//
// pbo.py's "PBO" is a single-config IS->OOS Sharpe degradation proxy, not a
// Bailey CSCV probability (see stats/pbo.py docstring). DSR is the real
// promotion gate; a systematic degradation signal (pbo >= PBO_DEGRADATION_MAX)
// can only DOWNGRADE a DSR-pass to CAUTION — it can never force REJECT on its
// own, and it is never required for ROBUST. INSUFFICIENT now keys on dsr alone.
//
// R2-2 (judgment-day round 2, miscalibrated threshold fix): 0.5 is the NULL
// CENTER of the block-0-anchored statistic (no systematic degradation), NOT
// a "half of splits degraded = caution" cutoff. `PBO_MAX=0.5` used to CAUTION
// ~half of statistically-neutral, DSR-passing strategies on coin-flip noise
// (smallest reachable trigger 18/35≈0.514). `PBO_DEGRADATION_MAX=0.65` sits
// clearly above the null center — only a value clearly indicating systematic
// degradation downgrades ROBUST->CAUTION.
describe('robustnessVerdict — G1: PBO downgrade-only semantics', () => {
  it('exports the exact threshold constants', () => {
    expect(DSR_MIN).toBe(0.6)
    expect(PBO_DEGRADATION_MAX).toBe(0.65)
  })

  it('exports VERDICT_COLORS for all three verdicts, each with fg !== bg', () => {
    expect(VERDICT_COLORS.ROBUST).toEqual({ bg: '#16a34a', fg: '#f0fdf4' })
    expect(VERDICT_COLORS.CAUTION).toEqual({ bg: '#fbbf24', fg: '#1c1400' })
    expect(VERDICT_COLORS.REJECT).toEqual({ bg: '#dc2626', fg: '#fef2f2' })
    for (const verdictName of Object.keys(VERDICT_COLORS)) {
      expect(VERDICT_COLORS[verdictName].fg).not.toBe(VERDICT_COLORS[verdictName].bg)
    }
  })

  it('dsr null -> INSUFFICIENT regardless of pbo', () => {
    expect(verdict(null, 0.4)).toBe('INSUFFICIENT')
    expect(verdict(null, null)).toBe('INSUFFICIENT')
  })

  it('dsr NaN -> INSUFFICIENT regardless of pbo', () => {
    expect(verdict(NaN, 0.1)).toBe('INSUFFICIENT')
  })

  it('dsr fails -> REJECT regardless of pbo (even a great pbo cannot rescue it)', () => {
    expect(verdict(0.1, 0.01)).toBe('REJECT')
    expect(verdict(0.1, null)).toBe('REJECT')
  })

  it('dsr passes + pbo null -> ROBUST (pbo is advisory, never required)', () => {
    expect(verdict(0.9, null)).toBe('ROBUST')
  })

  it('dsr passes + pbo below PBO_DEGRADATION_MAX -> ROBUST', () => {
    expect(verdict(0.9, 0.1)).toBe('ROBUST')
  })

  it('dsr passes + pbo at the null center (0.5) -> ROBUST, NOT CAUTION (R2-2)', () => {
    // 0.5 is the null center of the anchored statistic (no systematic
    // degradation) — it must never trigger a downgrade on its own.
    expect(verdict(0.9, 0.5)).toBe('ROBUST')
  })

  it('dsr passes + pbo in [0.5, 0.65) (near-null noise) -> ROBUST, NOT CAUTION (R2-2)', () => {
    expect(verdict(0.7, 0.5)).toBe('ROBUST')
    expect(verdict(0.7, 0.55)).toBe('ROBUST')
    expect(verdict(0.7, 0.6499)).toBe('ROBUST')
  })

  it('dsr passes + pbo >= PBO_DEGRADATION_MAX -> CAUTION (downgrade, never REJECT)', () => {
    expect(verdict(0.9, 0.65)).toBe('CAUTION')
    expect(verdict(0.9, 0.9)).toBe('CAUTION')
  })

  it('dsr boundary exactly DSR_MIN -> REJECT (not strictly greater)', () => {
    expect(verdict(0.6, 0.1)).toBe('REJECT')
  })

  it('improving dsr just past the boundary flips REJECT to ROBUST/CAUTION (monotonicity)', () => {
    expect(verdict(0.6, 0.1)).toBe('REJECT')
    expect(verdict(0.601, 0.1)).toBe('ROBUST')
  })
})

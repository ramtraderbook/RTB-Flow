import { describe, it, expect } from 'vitest'
import { verdict, DSR_MIN, PBO_MAX, VERDICT_COLORS } from './robustnessVerdict'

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

  it('null pbo -> INSUFFICIENT, never REJECT', () => {
    expect(verdict(0.7, null)).toBe('INSUFFICIENT')
    expect(verdict(0.7, null)).not.toBe('REJECT')
  })

  it('NaN dsr -> INSUFFICIENT, never REJECT', () => {
    expect(verdict(NaN, 0.4)).toBe('INSUFFICIENT')
  })

  it('NaN pbo -> INSUFFICIENT, never REJECT', () => {
    expect(verdict(0.7, NaN)).toBe('INSUFFICIENT')
  })

  it('both null -> INSUFFICIENT', () => {
    expect(verdict(null, null)).toBe('INSUFFICIENT')
  })

  it('a real REJECT (both conditions genuinely fail) still returns REJECT, not INSUFFICIENT', () => {
    expect(verdict(0.3, 0.9)).toBe('REJECT')
  })
})

describe('robustnessVerdict', () => {
  it('exports the exact threshold constants', () => {
    expect(DSR_MIN).toBe(0.6)
    expect(PBO_MAX).toBe(0.5)
  })

  it('exports VERDICT_COLORS for all three verdicts, each with fg !== bg', () => {
    expect(VERDICT_COLORS.ROBUST).toEqual({ bg: '#16a34a', fg: '#f0fdf4' })
    expect(VERDICT_COLORS.CAUTION).toEqual({ bg: '#fbbf24', fg: '#1c1400' })
    expect(VERDICT_COLORS.REJECT).toEqual({ bg: '#dc2626', fg: '#fef2f2' })
    for (const verdictName of Object.keys(VERDICT_COLORS)) {
      expect(VERDICT_COLORS[verdictName].fg).not.toBe(VERDICT_COLORS[verdictName].bg)
    }
  })

  it('dsr boundary exactly 0.6 -> not ROBUST (not strictly greater)', () => {
    expect(verdict(0.6, 0.4)).not.toBe('ROBUST')
  })

  it('dsr boundary exactly 0.6 with pbo otherwise passing -> CAUTION (monotonic, not a REJECT escalation)', () => {
    expect(verdict(0.6, 0.1)).toBe('CAUTION')
  })

  it('pbo boundary exactly 0.5 -> not ROBUST (not strictly less)', () => {
    expect(verdict(0.7, 0.5)).not.toBe('ROBUST')
  })

  it('pbo boundary exactly 0.5 with dsr otherwise passing -> CAUTION', () => {
    expect(verdict(0.9, 0.5)).toBe('CAUTION')
  })

  it('both boundaries simultaneously (dsr=0.6, pbo=0.5) -> REJECT (neither condition holds)', () => {
    expect(verdict(0.6, 0.5)).toBe('REJECT')
  })

  it('improving dsr just past the boundary flips CAUTION to ROBUST (monotonicity)', () => {
    expect(verdict(0.6, 0.1)).toBe('CAUTION')
    expect(verdict(0.601, 0.1)).toBe('ROBUST')
  })

  it('both thresholds pass -> ROBUST', () => {
    expect(verdict(0.7, 0.4)).toBe('ROBUST')
  })

  it('only dsr ok -> CAUTION', () => {
    expect(verdict(0.7, 0.6)).toBe('CAUTION')
  })

  it('only pbo ok -> CAUTION', () => {
    expect(verdict(0.5, 0.4)).toBe('CAUTION')
  })

  it('null dsr -> INSUFFICIENT, not REJECT (C2 — insufficient data is not a failed test)', () => {
    expect(verdict(null, 0.4)).toBe('INSUFFICIENT')
  })

  it('null pbo -> INSUFFICIENT, not REJECT', () => {
    expect(verdict(0.7, null)).toBe('INSUFFICIENT')
  })

  it('NaN dsr -> INSUFFICIENT, not REJECT', () => {
    expect(verdict(NaN, 0.4)).toBe('INSUFFICIENT')
  })
})

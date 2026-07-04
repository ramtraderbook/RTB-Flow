import { describe, it, expect } from 'vitest'
import { verdict, DSR_MIN, PBO_MAX, VERDICT_COLORS } from './robustnessVerdict'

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

  it('null dsr -> REJECT (degenerate)', () => {
    expect(verdict(null, 0.4)).toBe('REJECT')
  })

  it('null pbo -> REJECT (degenerate)', () => {
    expect(verdict(0.7, null)).toBe('REJECT')
  })

  it('NaN dsr -> REJECT (degenerate)', () => {
    expect(verdict(NaN, 0.4)).toBe('REJECT')
  })
})

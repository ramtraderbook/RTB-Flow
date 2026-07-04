import { describe, it, expect } from 'vitest'
import { verdict, DSR_MIN, PBO_MAX, VERDICT_COLORS } from './robustnessVerdict'

describe('robustnessVerdict', () => {
  it('exports the exact threshold constants', () => {
    expect(DSR_MIN).toBe(0.6)
    expect(PBO_MAX).toBe(0.5)
  })

  it('exports VERDICT_COLORS for all three verdicts', () => {
    expect(VERDICT_COLORS.ROBUST).toEqual({ bg: '#16a34a', fg: '#34d399' })
    expect(VERDICT_COLORS.CAUTION).toEqual({ bg: '#fbbf24', fg: '#fbbf24' })
    expect(VERDICT_COLORS.REJECT).toEqual({ bg: '#dc2626', fg: '#f87171' })
  })

  it('dsr boundary exactly 0.6 -> REJECT (not strictly greater)', () => {
    expect(verdict(0.6, 0.4)).toBe('REJECT')
  })

  it('pbo boundary exactly 0.5 -> REJECT (not strictly less)', () => {
    expect(verdict(0.7, 0.5)).toBe('REJECT')
  })

  it('both boundaries simultaneously (dsr=0.6, pbo=0.5) -> REJECT', () => {
    expect(verdict(0.6, 0.5)).toBe('REJECT')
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

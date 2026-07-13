import { describe, it, expect } from 'vitest'
import { verdict, DSR_MIN, VERDICT_COLORS } from './robustnessVerdict'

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

// ── H4 (HIGH, fix R2, root fix) — PBO removed from verdict() entirely ──────
//
// No enumeration scheme rescues a single-config PBO (proven empirically this
// session — averaging over all anchor blocks re-pins it at 0.5, closed under
// complement again; temporal walk-forward has even higher variance
// std~0.34; the block-0 anchor used by stats/pbo.py has std~0.16 and swings
// 0->1 depending on which block is anchored). DSR is now the SOLE gate:
// INSUFFICIENT if dsr is null/NaN, REJECT if dsr <= DSR_MIN, else ROBUST.
// The `pbo` argument is accepted (ignored) for call-site compatibility.
describe('robustnessVerdict — H4: DSR is the sole gate, PBO is never consulted', () => {
  it('exports the exact threshold constant', () => {
    expect(DSR_MIN).toBe(0.6)
  })

  it('exports VERDICT_COLORS for ROBUST/CAUTION/REJECT, each with fg !== bg', () => {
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

  it('dsr passes -> ROBUST regardless of pbo (pbo is never consulted)', () => {
    expect(verdict(0.9, null)).toBe('ROBUST')
    expect(verdict(0.9, 0.1)).toBe('ROBUST')
    expect(verdict(0.9, 0.5)).toBe('ROBUST')
    // Even a pbo that would have been "clearly degrading" under the old
    // downgrade-only logic no longer demotes the verdict at all.
    expect(verdict(0.9, 0.9)).toBe('ROBUST')
  })

  it('dsr boundary exactly DSR_MIN -> REJECT (not strictly greater)', () => {
    expect(verdict(0.6, 0.1)).toBe('REJECT')
  })

  it('improving dsr just past the boundary flips REJECT to ROBUST (monotonicity)', () => {
    expect(verdict(0.6, 0.1)).toBe('REJECT')
    expect(verdict(0.601, 0.1)).toBe('ROBUST')
  })

  it('verdict() works with no pbo argument at all (backward-compatible call sites)', () => {
    expect(verdict(0.9)).toBe('ROBUST')
    expect(verdict(0.1)).toBe('REJECT')
    expect(verdict(null)).toBe('INSUFFICIENT')
  })
})

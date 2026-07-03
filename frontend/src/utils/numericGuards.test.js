/**
 * Tests for numericGuards — shared numeric validation/clamp helpers.
 *
 * clampPositive: used by ConfigPanel's manual override inputs (sl_pct, tp1_rr,
 * tp1_close_pct, max_hold_seconds, base_pct, max_pct, fixed_usd_amount) so
 * negative/zero/NaN values never reach the YAML sent to the backtester
 * (JD Round 3 B-1 FIX 4).
 *
 * numericParamsValid: used by NautilusPanel's RUN button guard so capital/
 * leverage/slippage/fees never travel as NaN/null to the backend
 * (JD Round 3 B-1 FIX 1).
 */
import { describe, it, expect } from 'vitest'
import { clampPositive, numericParamsValid } from './numericGuards'

describe('clampPositive', () => {
  it('returns the value unchanged when already >= min', () => {
    expect(clampPositive(0.5, { min: 0.1 })).toBe(0.5)
  })

  it('clamps up to min when value is below min', () => {
    expect(clampPositive(0.01, { min: 0.1 })).toBe(0.1)
  })

  it('clamps up to min when value is zero', () => {
    expect(clampPositive(0, { min: 0.1 })).toBe(0.1)
  })

  it('clamps up to min when value is negative', () => {
    expect(clampPositive(-5, { min: 1 })).toBe(1)
  })

  it('clamps to min when value is NaN', () => {
    expect(clampPositive(NaN, { min: 60 })).toBe(60)
  })

  it('clamps down to max when a max is provided and exceeded', () => {
    expect(clampPositive(150, { min: 1, max: 100 })).toBe(100)
  })

  it('defaults min to a small positive number when not provided', () => {
    expect(clampPositive(-1)).toBeGreaterThan(0)
  })
})

describe('numericParamsValid', () => {
  const base = { capital: '500', leverage: '5', slippagePct: '0.01', feesPct: '0.055' }

  it('accepts good values', () => {
    expect(numericParamsValid(base)).toBe(true)
  })

  it('rejects empty capital (parses to NaN)', () => {
    expect(numericParamsValid({ ...base, capital: '' })).toBe(false)
  })

  it('rejects capital <= 0', () => {
    expect(numericParamsValid({ ...base, capital: '0' })).toBe(false)
    expect(numericParamsValid({ ...base, capital: '-10' })).toBe(false)
  })

  it('rejects leverage below 1', () => {
    expect(numericParamsValid({ ...base, leverage: '0' })).toBe(false)
  })

  it('rejects empty leverage', () => {
    expect(numericParamsValid({ ...base, leverage: '' })).toBe(false)
  })

  it('rejects negative slippagePct', () => {
    expect(numericParamsValid({ ...base, slippagePct: '-0.01' })).toBe(false)
  })

  it('accepts zero slippagePct/feesPct', () => {
    expect(numericParamsValid({ ...base, slippagePct: '0', feesPct: '0' })).toBe(true)
  })

  it('rejects empty feesPct', () => {
    expect(numericParamsValid({ ...base, feesPct: '' })).toBe(false)
  })

  it('rejects non-numeric strings', () => {
    expect(numericParamsValid({ ...base, capital: 'abc' })).toBe(false)
  })
})

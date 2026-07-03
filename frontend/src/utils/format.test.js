/**
 * Tests for format.js — European numeric format contract (CLAUDE.md rule:
 * dot=thousands, comma=decimal). Every assertion here locks a regression a
 * UI dev could silently break by touching locale options.
 */
import { describe, it, expect } from 'vitest'
import {
  formatNumber,
  formatBTC,
  formatUSD,
  formatPercent,
  formatPercent2,
  formatQty,
  formatSigned,
  formatPriceLevel,
  formatTime,
  formatTimeMs,
} from './format'

describe('formatNumber', () => {
  it('returns em-dash for null/undefined/NaN', () => {
    expect(formatNumber(null)).toBe('—')
    expect(formatNumber(undefined)).toBe('—')
    expect(formatNumber(NaN)).toBe('—')
  })

  it('formats a 5-digit number with dot thousands + comma decimals', () => {
    const out = formatNumber(95432.5)
    expect(out).toBe('95.432,50')
  })

  it('groups thousands from 4 digits (es-AR contract: 1.234,50)', () => {
    // es-AR groups from 4 digits, matching the project numeric-format contract
    // (CLAUDE.md example 1.234,5678 BTC). es-ES would NOT group here (1234,50).
    const out = formatNumber(1234.5)
    expect(out).toBe('1.234,50')
  })

  it('respects the decimals param', () => {
    expect(formatNumber(95432.5, 0)).toBe('95.433')
    expect(formatNumber(1234.5678, 4)).toBe('1.234,5678')
  })

  it('groups thousands for large numbers', () => {
    expect(formatNumber(1234567.89)).toContain('.')
    expect(formatNumber(1234567.89)).toBe('1.234.567,89')
  })
})

describe('formatBTC / formatUSD / formatPriceLevel', () => {
  it('formatBTC appends " BTC" suffix with 4 decimals', () => {
    expect(formatBTC(1.5)).toBe('1,5000 BTC')
  })

  it('formatUSD prefixes with "$" and 2 decimals', () => {
    expect(formatUSD(95432.5)).toBe('$95.432,50')
  })

  it('formatPriceLevel has NO decimals', () => {
    expect(formatPriceLevel(95432.789)).toBe('95.433')
    expect(formatPriceLevel(95432.789)).not.toContain(',')
  })

  it('formatPriceLevel returns em-dash for null/NaN', () => {
    expect(formatPriceLevel(null)).toBe('—')
    expect(formatPriceLevel(NaN)).toBe('—')
  })
})

describe('formatPercent (4 decimals) / formatPercent2 (2 decimals)', () => {
  it('formatPercent adds "+" for values >= 0 and "%" suffix', () => {
    expect(formatPercent(0.12345)).toBe('+0,1235%')
    expect(formatPercent(0)).toBe('+0,0000%')
  })

  it('formatPercent has intrinsic "-" for negatives (no double sign)', () => {
    expect(formatPercent(-0.12345)).toBe('-0,1235%')
  })

  it('formatPercent returns em-dash for null/NaN', () => {
    expect(formatPercent(null)).toBe('—')
    expect(formatPercent(NaN)).toBe('—')
  })

  it('formatPercent2 uses 2 decimals', () => {
    expect(formatPercent2(1.2345)).toBe('+1,23%')
    expect(formatPercent2(-1.2345)).toBe('-1,23%')
  })

  it('formatPercent2 returns em-dash for null/NaN', () => {
    expect(formatPercent2(undefined)).toBe('—')
  })
})

describe('formatQty — adaptive decimals', () => {
  it('>=1000 uses K notation with 1 decimal', () => {
    expect(formatQty(1500)).toBe('1,5K')
    expect(formatQty(1000)).toBe('1,0K')
  })

  it('>=100 and <1000 uses 1 decimal, no K', () => {
    expect(formatQty(150.44)).toBe('150,4')
  })

  it('<100 uses 2 decimals', () => {
    expect(formatQty(12.345)).toBe('12,35')
  })

  it('handles negatives via abs() for bucket thresholds but preserves sign in output', () => {
    expect(formatQty(-1500)).toBe('-1,5K')
    expect(formatQty(-12.345)).toBe('-12,35')
  })

  it('returns em-dash for null/undefined/NaN', () => {
    expect(formatQty(null)).toBe('—')
    expect(formatQty(undefined)).toBe('—')
    expect(formatQty(NaN)).toBe('—')
  })
})

describe('formatSigned', () => {
  it('adds "+" only for strictly positive values', () => {
    expect(formatSigned(5)).toBe('+5,00')
  })

  it('does NOT add "+" for zero', () => {
    expect(formatSigned(0)).toBe('0,00')
  })

  it('negative values carry intrinsic "-" from formatNumber', () => {
    expect(formatSigned(-5)).toBe('-5,00')
  })

  it('returns em-dash for null/NaN', () => {
    expect(formatSigned(null)).toBe('—')
    expect(formatSigned(NaN)).toBe('—')
  })
})

describe('formatTime / formatTimeMs', () => {
  // Fixed UTC timestamp: 2023-11-14T22:13:20.000Z
  const ts = Date.parse('2023-11-14T22:13:20.000Z')

  it('formatTime returns HH:MM:SS in UTC', () => {
    expect(formatTime(ts)).toBe('22:13:20')
  })

  it('formatTimeMs returns the same HH:MM:SS shape', () => {
    expect(formatTimeMs(ts)).toBe('22:13:20')
  })

  it('both return em-dash for falsy timestamps', () => {
    expect(formatTime(0)).toBe('—')
    expect(formatTime(null)).toBe('—')
    expect(formatTimeMs(0)).toBe('—')
    expect(formatTimeMs(undefined)).toBe('—')
  })
})

/**
 * Tests for formatNumber.js — European (es-AR) numeric format contract used
 * for trade/PnL displays, plus duration and timestamp formatting.
 */
import { describe, it, expect } from 'vitest'
import { formatNumber, formatPrice, formatPnl, formatPct, formatDuration, formatTimestamp } from './formatNumber'

describe('formatNumber (es-AR)', () => {
  it('formats with European separators', () => {
    expect(formatNumber(1234.5)).toBe('1.234,50')
  })

  it('returns em-dash for null/undefined/NaN', () => {
    expect(formatNumber(null)).toBe('—')
    expect(formatNumber(undefined)).toBe('—')
    expect(formatNumber(NaN)).toBe('—')
  })
})

describe('formatPrice', () => {
  it('prefixes with "$" and uses 2 decimals', () => {
    expect(formatPrice(95432.5)).toBe('$95.432,50')
  })

  it('returns em-dash for null/NaN', () => {
    expect(formatPrice(null)).toBe('—')
    expect(formatPrice(NaN)).toBe('—')
  })
})

describe('formatPnl', () => {
  it('adds "+" for values >= 0', () => {
    expect(formatPnl(100)).toBe('+100,00')
    expect(formatPnl(0)).toBe('+0,00')
  })

  it('negative values carry intrinsic "-"', () => {
    expect(formatPnl(-100)).toBe('-100,00')
  })

  it('returns em-dash for null/NaN', () => {
    expect(formatPnl(null)).toBe('—')
    expect(formatPnl(NaN)).toBe('—')
  })
})

describe('formatPct', () => {
  it('adds "+" for values >= 0 and "%" suffix', () => {
    expect(formatPct(1.234)).toBe('+1,23%')
    expect(formatPct(0)).toBe('+0,00%')
  })

  it('negative values carry intrinsic "-"', () => {
    expect(formatPct(-1.234)).toBe('-1,23%')
  })

  it('returns em-dash for null/NaN', () => {
    expect(formatPct(null)).toBe('—')
    expect(formatPct(NaN)).toBe('—')
  })
})

describe('formatDuration', () => {
  it('formats seconds under a minute as "Ns"', () => {
    expect(formatDuration(30)).toBe('30s')
  })

  it('formats minutes+seconds as "Mm Ss"', () => {
    expect(formatDuration(75)).toBe('1m 15s')
  })

  it('formats hours+minutes+seconds as "Hh Mm Ss"', () => {
    expect(formatDuration(3661)).toBe('1h 1m 1s')
  })

  it('rounds fractional seconds', () => {
    expect(formatDuration(29.6)).toBe('30s')
  })

  it('returns em-dash for null/NaN', () => {
    expect(formatDuration(null)).toBe('—')
    expect(formatDuration(NaN)).toBe('—')
  })
})

describe('formatTimestamp', () => {
  it('returns a non-empty date-time string for a valid ms timestamp', () => {
    const ts = Date.parse('2026-03-12T14:32:18.000Z')
    const out = formatTimestamp(ts)
    expect(out).not.toBe('—')
    expect(out.length).toBeGreaterThan(0)
    // Contains date separators and time separators consistent with the format.
    expect(out).toMatch(/\d{2}\/\d{2}\/\d{4}/)
    expect(out).toMatch(/\d{2}:\d{2}:\d{2}/)
  })

  it('returns em-dash for falsy/invalid input', () => {
    expect(formatTimestamp(null)).toBe('—')
    expect(formatTimestamp(undefined)).toBe('—')
    expect(formatTimestamp(0)).toBe('—')
    expect(formatTimestamp('not-a-date')).toBe('—')
  })
})

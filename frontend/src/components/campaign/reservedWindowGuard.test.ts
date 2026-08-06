import { describe, it, expect } from 'vitest'
import { redactReservedWindowKeys } from './reservedWindowGuard'

describe('redactReservedWindowKeys', () => {
  it('leaves a payload with no reserved keys untouched, redacted=false', () => {
    const input = { result_class: 'VALIDATED', signals_present: true, is_from: '2026-01-01' }
    const { value, redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(false)
    expect(value).toEqual(input)
  })

  it('strips a top-level oos_from/oos_to and flags redacted=true', () => {
    const input = { oos_from: '2026-07-01', oos_to: '2026-07-08', result_class: 'VALIDATED' }
    const { value, redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(true)
    expect(value).toEqual({ result_class: 'VALIDATED' })
  })

  it('strips a NESTED oos_from/oos_to (mirrors approved_for_paper sub-blocks)', () => {
    const input = {
      scenarios: { verdict: 'PASS', window: { oos_from: '2026-07-01', oos_to: '2026-07-08' } },
      latency: { verdict: 'PASS' },
    }
    const { value, redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(true)
    expect(value).toEqual({
      scenarios: { verdict: 'PASS', window: {} },
      latency: { verdict: 'PASS' },
    })
  })

  it('strips a reserved key nested inside an array of objects', () => {
    const input = { examples: [{ matched: true }, { matched: false, oos_from: '2026-07-01' }] }
    const { value, redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(true)
    expect(value).toEqual({ examples: [{ matched: true }, { matched: false }] })
  })

  it('is case-insensitive on the reserved key name', () => {
    const input = { OOS_FROM: '2026-07-01' }
    const { redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(true)
  })

  it('never flags a key that merely CONTAINS oos_from as a substring', () => {
    const input = { not_oos_from_really: 'x', oos_from_note: 'y' }
    const { redacted, value } = redactReservedWindowKeys(input)
    expect(redacted).toBe(false)
    expect(value).toEqual(input)
  })

  it('passes through null/primitive values untouched', () => {
    expect(redactReservedWindowKeys(null).value).toBeNull()
    expect(redactReservedWindowKeys('x').value).toBe('x')
    expect(redactReservedWindowKeys(42).value).toBe(42)
  })

  // ── Judgment Day finding C: reserved keys smuggled inside a STRING value ─

  it('detects and redacts a reserved key smuggled inside a stringified-JSON top-level value', () => {
    const input = '{"threshold": 0.5, "oos_from": "2026-07-01", "oos_to": "2026-07-08"}'
    const { value, redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(true)
    expect(value).not.toMatch(/2026-07-01/)
    expect(value).not.toMatch(/2026-07-08/)
  })

  it('detects a reserved key inside a stringified-JSON blob nested as an object VALUE (not just a key)', () => {
    const input = { evidence: '{"oos_from":"2026-07-01"}' }
    const { value, redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(true)
    expect((value as Record<string, unknown>).evidence).not.toMatch(/2026-07-01/)
  })

  it('leaves a stringified-JSON blob with no reserved keys untouched', () => {
    const input = '{"threshold": 0.5, "window": "long"}'
    const { value, redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(false)
    expect(value).toBe(input)
  })

  it('does NOT attempt to redact arbitrary prose containing a date-shaped substring (documented scope boundary)', () => {
    const input = 'window 2026-07-01..2026-07-08'
    const { value, redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(false)
    expect(value).toBe(input)
  })

  it('does not choke on a malformed JSON-looking string', () => {
    const input = '{not: valid json'
    const { value, redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(false)
    expect(value).toBe(input)
  })

  // ── Judgment Day round 2 finding C: two guard bypasses ─────────────────

  it('detects a reserved key smuggled inside DOUBLE-ENCODED (nested stringified) JSON', () => {
    const input = '{"inner": "{\\"oos_from\\": \\"2026-07-01\\"}"}'
    const { value, redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(true)
    expect(value).not.toMatch(/2026-07-01/)
  })

  it('redacts a JSON-shaped but malformed (truncated) string that still leaks a reserved key — fail-closed', () => {
    const input = '{"reason": "mismatch", "oos_from": "2026-07-01"'
    const { value, redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(true)
    expect(value).not.toMatch(/2026-07-01/)
  })

  it('still does not choke on malformed JSON-looking text that has no reserved key (no false positive)', () => {
    const input = '{"reason": "mismatch", "actor": "campaign.oos_from_note"'
    const { value, redacted } = redactReservedWindowKeys(input)
    expect(redacted).toBe(false)
    expect(value).toBe(input)
  })
})

/**
 * Tests for selectors.js — pickByPrefix es la base de los selectores acotados
 * de Zustand (evita re-renders de tablas cuando cambia un campo del módulo
 * que no muestran). Cobertura: prefijo simple, múltiples prefijos, sin
 * coincidencias, null/undefined, y no-leakage de otros prefijos.
 */
import { describe, it, expect } from 'vitest'
import { pickByPrefix } from './selectors'

describe('pickByPrefix', () => {
  it('filters keys matching a single prefix', () => {
    const obj = { cvd_5m: 1, cvd_15m: 2, delta_5m: 3 }
    expect(pickByPrefix(obj, ['cvd_'])).toEqual({ cvd_5m: 1, cvd_15m: 2 })
  })

  it('filters keys matching any of multiple prefixes', () => {
    const obj = { cvd_5m: 1, delta_5m: 2, vwap_5m: 3 }
    expect(pickByPrefix(obj, ['cvd_', 'delta_'])).toEqual({ cvd_5m: 1, delta_5m: 2 })
  })

  it('returns empty object when no keys match', () => {
    const obj = { cvd_5m: 1, delta_5m: 2 }
    expect(pickByPrefix(obj, ['imbalance_'])).toEqual({})
  })

  it('returns empty object for null or undefined input', () => {
    expect(pickByPrefix(null, ['cvd_'])).toEqual({})
    expect(pickByPrefix(undefined, ['cvd_'])).toEqual({})
  })

  it('returns empty object for empty or missing prefixes list', () => {
    const obj = { cvd_5m: 1 }
    expect(pickByPrefix(obj, [])).toEqual({})
    expect(pickByPrefix(obj, undefined)).toEqual({})
  })

  it('does not leak keys from other prefixes/families', () => {
    const obj = { cvd_5m: 1, cvd_slope_5m: 2, delta_5m: 3, imbalance_ratio: 4 }
    const result = pickByPrefix(obj, ['cvd_'])
    expect(result).toEqual({ cvd_5m: 1, cvd_slope_5m: 2 })
    expect(result).not.toHaveProperty('delta_5m')
    expect(result).not.toHaveProperty('imbalance_ratio')
  })
})

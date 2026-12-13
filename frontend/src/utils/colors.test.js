import { describe, it, expect } from 'vitest'
import { tfColor, TF_ROLE_COLORS } from './colors'

describe('tfColor', () => {
  it('returns the stable hex color for each known timeframe', () => {
    expect(tfColor('5m')).toBe('#34d399')
    expect(tfColor('15m')).toBe('#22d3ee')
    expect(tfColor('1h')).toBe('#60a5fa')
    expect(tfColor('4h')).toBe('#a78bfa')
    expect(tfColor('1D')).toBe('#fb923c')
    expect(tfColor('1W')).toBe('#94a3b8')
  })

  it('returns the neutral gray fallback for an unknown timeframe', () => {
    expect(tfColor('unknown-tf')).toBe('#94a3b8')
    expect(tfColor(undefined)).toBe('#94a3b8')
  })
})

describe('TF_ROLE_COLORS', () => {
  it('exposes bg+text pair for each operative role', () => {
    expect(TF_ROLE_COLORS['Scalping']).toEqual({ bg: '#0a2a20', text: '#34d399' })
    expect(TF_ROLE_COLORS['Macro/IA']).toEqual({ bg: '#3a2015', text: '#fb923c' })
  })

  it("role text color matches the corresponding TF's tfColor", () => {
    expect(TF_ROLE_COLORS['Scalping'].text).toBe(tfColor('5m'))
    expect(TF_ROLE_COLORS['Intradía'].text).toBe(tfColor('15m'))
  })
})

import { describe, it, expect } from 'vitest'
import { stripSignalEmoji } from './textFormat'

describe('stripSignalEmoji', () => {
  it('strips 🔍 with a following space', () => {
    expect(stripSignalEmoji('🔍 Bullish tap')).toBe('Bullish tap')
  })

  it('strips ⚠️ (with variation selector) with a following space', () => {
    expect(stripSignalEmoji('⚠️ Trapped longs')).toBe('Trapped longs')
  })

  it('leaves a string with no leading emoji unchanged', () => {
    expect(stripSignalEmoji('Neutral')).toBe('Neutral')
  })

  it('strips the emoji even without a following space', () => {
    expect(stripSignalEmoji('🔍Sin espacio')).toBe('Sin espacio')
  })

  it('returns an empty string for empty/falsy input', () => {
    expect(stripSignalEmoji('')).toBe('')
  })
})

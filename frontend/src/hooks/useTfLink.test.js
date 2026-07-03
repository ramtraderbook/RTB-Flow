/**
 * Tests for the pure `tfHighlight` export from useTfLink.ts. The hook itself
 * (useTfLink) subscribes to the uiStore/React and is out of scope here.
 */
import { describe, it, expect } from 'vitest'
import { tfHighlight } from './useTfLink'
import { tfColor } from '../utils/colors'

describe('tfHighlight', () => {
  it('returns null when not active', () => {
    expect(tfHighlight(false, '5m')).toBeNull()
  })

  it('returns a style object with boxShadow containing the TF color when active', () => {
    const style = tfHighlight(true, '5m')
    expect(style).not.toBeNull()
    expect(style.boxShadow).toContain(tfColor('5m'))
    expect(style).toHaveProperty('backgroundColor')
  })

  it('uses the correct color per timeframe', () => {
    const style1h = tfHighlight(true, '1h')
    expect(style1h.boxShadow).toContain(tfColor('1h'))
    expect(style1h.boxShadow).not.toContain(tfColor('5m'))
  })
})

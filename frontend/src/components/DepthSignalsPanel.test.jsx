import { render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import DepthSignalsPanel from './DepthSignalsPanel'

vi.mock('../hooks/useStore', () => ({
  default: (selector) => selector({ indicators: { depth: { bid_wall_count: 1, ask_wall_count: 1, stacking_bid_volume_5m: 1 } } }),
}))

describe('DepthSignalsPanel palette', () => {
  it('distinguishes empty chrome from neutral direction and preserves bullish data', () => {
    render(<DepthSignalsPanel />)
    const pulling = screen.getByText('Pulling').parentElement
    expect(within(pulling).getAllByText('—')).toHaveLength(2)
    for (const empty of within(pulling).getAllByText('—')) {
      expect(empty.getAttribute('style')).toContain('var(--color-text-muted)')
    }
    expect(screen.getByText('⚪ Neutral').getAttribute('style')).toContain('var(--color-neutral)')
    expect(screen.getByText('🟢 Bullish')).toHaveStyle({ color: '#22c55e' })
  })
})

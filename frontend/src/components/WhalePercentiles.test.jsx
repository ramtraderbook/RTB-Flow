import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import WhalePercentiles from './WhalePercentiles'

vi.mock('../hooks/useStore', () => ({ default: (selector) => selector({ indicators: { orderflow: {
  aggressive_percentile_15m: { total_whale_pct: 97, whale_buy_pct: 96, whale_sell_pct: 98, regime: 'EXTREME', dominant: 'SELL' },
} } }) }))

describe('WhalePercentiles alternate row contrast', () => {
  it('uses semantic red for red data on the alternate row', () => {
    render(<WhalePercentiles />)
    for (const text of ['P96', 'P98', 'P97', 'EXTREMO', 'SELL ▼']) {
      const element = screen.getByText(text)
      expect(element.style.color).toBe('rgb(239, 68, 68)')
      expect(element.style.boxShadow).toBe('')
    }
  })
})

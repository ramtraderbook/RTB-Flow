import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ImbalanceTable from './ImbalanceTable'

vi.mock('../hooks/useStore', () => ({ default: (selector) => selector({ indicators: { orderflow: {
  imbalance_buy_count_5m: 0, imbalance_sell_count_5m: 0,
  imbalance_buy_count_1h: 2, imbalance_sell_count_1h: 3,
} } }) }))
vi.mock('../hooks/useTfLink', () => ({ useTfLink: () => ({ rowProps: () => ({}) }), tfHighlight: () => ({}) }))
vi.mock('../stores/sparklineStore', () => ({ default: (selector) => selector({ buffers: {} }) }))
vi.mock('./Sparkline', () => ({ default: () => null }))

afterEach(cleanup)

describe('imbalance count data colours', () => {
  it.each([
    ['5m', 'buy', 2, '0', 'var(--color-neutral)'],
    ['5m', 'sell', 3, '0', 'var(--color-neutral)'],
    ['15m', 'buy', 2, '—', 'var(--color-text-muted)'],
    ['15m', 'sell', 3, '—', 'var(--color-text-muted)'],
    ['1h', 'buy', 2, '2', 'rgb(34, 197, 94)'],
    ['1h', 'sell', 3, '3', 'rgb(239, 68, 68)'],
  ])('renders %s %s count with its data tone', (tf, _side, index, value, color) => {
    const row = screenRow(tf)
    expect(within(row.children[index]).getByText(value).style.color).toBe(color)
  })
})

function screenRow(tf) {
  render(<ImbalanceTable />)
  return screen.getByText(tf).parentElement
}

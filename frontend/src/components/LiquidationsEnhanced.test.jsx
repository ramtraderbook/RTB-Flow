import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'
import LiquidationsEnhanced from './LiquidationsEnhanced'
import useStore from '../hooks/useStore'

afterEach(cleanup)

it('retains liquidation direction colors and uses the zebra token', () => {
  useStore.setState({ indicators: { orderflow: {} } })
  render(<LiquidationsEnhanced />)
  const row = screen.getByText('15m').closest('.rounded.p-3')
  expect(row.style.backgroundColor).toBe('var(--color-row-alt)')
  expect(within(row).getByText('Longs').nextElementSibling.style.color).toBe('rgb(239, 68, 68)')
})

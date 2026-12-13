import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import PriceLevelsTable from './PriceLevelsTable'
import useStore from '../hooks/useStore'

afterEach(cleanup)
it('keeps low level red and applies the row separator token', () => {
  useStore.setState({ price: { last: 1000 }, indicators: { general: { price_low_daily: 500 } } })
  render(<PriceLevelsTable />)
  const low = screen.getByText('500')
  expect(low.style.color).toBe('rgb(239, 68, 68)')
  expect(low.parentElement.style.borderBottom).toContain('var(--color-border-row)')
})

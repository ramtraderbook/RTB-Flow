import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import NakedVpocsCrossTable from './NakedVpocsCrossTable'
import useStore from '../hooks/useStore'

afterEach(cleanup)
it('keeps resistance color and tokenizes the row separator', () => {
  useStore.setState({ indicators: { orderflow: { naked_vpoc_nearest_above_5m: 100, naked_vpoc_count_5m: 1 } } })
  render(<NakedVpocsCrossTable />)
  const price = screen.getByText('$100')
  expect(price.style.color).toBe('rgb(244, 63, 94)')
  expect(price.parentElement.style.borderBottom).toContain('var(--color-border-row)')
})

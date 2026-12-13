import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import VwapTable from './VwapTable'
import useStore from '../hooks/useStore'

afterEach(cleanup)
it('keeps negative deviation semantic while using zebra chrome', () => {
  useStore.setState({ metrics: { '15m': { vwap: 200 } }, price: { last: 100 } })
  render(<VwapTable />)
  const deviation = screen.getByText('↓ -50,0000%')
  expect(deviation.className).toContain('text-[#ef4444]')
  expect(deviation.parentElement.style.backgroundColor).toBe('var(--color-row-alt)')
})

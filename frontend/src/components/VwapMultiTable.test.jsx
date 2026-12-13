import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import VwapMultiTable from './VwapMultiTable'
import useStore from '../hooks/useStore'

afterEach(cleanup)
it('keeps negative VWAP position red on tokenized rows', () => {
  useStore.setState({ indicators: { general: { vwap_weekly_position: 'BELOW' } } })
  render(<VwapMultiTable />)
  const position = screen.getByText('↓ BELOW')
  expect(position.style.color).toBe('rgb(239, 68, 68)')
  expect(position.parentElement.style.backgroundColor).toBe('var(--color-row-alt)')
})

import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'
import CVDTable from './CVDTable'
import useStore from '../hooks/useStore'

afterEach(cleanup)

describe('CVDTable chrome', () => {
  it('distinguishes missing and neutral CVD values', () => {
    useStore.setState({ indicators: { general: {}, depth: {}, orderflow: { cvd_5m: 0 } } })
    render(<CVDTable />)
    const zeroRow = screen.getByText('5m').parentElement
    const missingRow = screen.getByText('1h').parentElement
    expect(within(zeroRow).getByText('0,00').style.color).toBe('var(--color-neutral)')
    expect(within(missingRow).getAllByText('—')[0].style.color).toBe('var(--color-text-muted)')
  })

  it('uses a readable negative value and red marker on alternate rows', () => {
    useStore.setState({ indicators: { general: {}, depth: {}, orderflow: { cvd_15m: -5 } } })
    render(<CVDTable />)
    const row = screen.getByText('15m').parentElement
    expect(row.style.backgroundColor).toBe('var(--color-row-alt)')
    const value = within(row).getByText('-5,00')
    expect(value.style.color).toBe('var(--color-text)')
    expect(value.querySelector('[aria-hidden="true"]').style.color).toBe('rgb(239, 68, 68)')
  })
})

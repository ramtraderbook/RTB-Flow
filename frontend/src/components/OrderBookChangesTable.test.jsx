import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import OrderBookChangesTable from './OrderBookChangesTable'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })
it('uses chrome selection for bucket and window controls', () => {
  vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})))
  render(<OrderBookChangesTable />)
  expect(screen.getByTitle('Ventana 1h').style.background).toBe('var(--color-primary-wash)')
  expect(screen.getByTitle('Bucket $100').style.border).toContain('var(--color-primary)')
})

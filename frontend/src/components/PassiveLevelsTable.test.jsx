import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import PassiveLevelsTable from './PassiveLevelsTable'
import usePassiveLevelsStore from '../stores/passiveLevelsStore'

describe('PassiveLevelsTable preset requests', () => {
  beforeEach(() => {
    localStorage.clear()
    usePassiveLevelsStore.setState({
      bids: [],
      asks: [],
      currentPrice: 0,
      preset: 'MEDIUM',
      lastUpdateTs: 0,
      stale: false,
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('uses Neural selection chrome for the active preset', () => {
    global.fetch = vi.fn(async () => ({ ok: false }))
    render(<PassiveLevelsTable />)
    expect(screen.getByRole('button', { name: 'MEDIUM' }).getAttribute('style')).toContain('var(--color-primary-wash)')
  })

  it('issues one request for each intentional preset change', async () => {
    const requests = []
    global.fetch = vi.fn(async (url, init) => {
      requests.push({ url: String(url), signal: init?.signal })
      const preset = new URL(String(url), 'http://localhost').searchParams.get('preset')
      return {
        ok: true,
        json: async () => ({ preset, bids: [], asks: [], current_price: 0 }),
      }
    })

    render(<PassiveLevelsTable />)
    await waitFor(() => expect(requests).toHaveLength(1))

    await userEvent.click(screen.getByRole('button', { name: 'WIDE' }))

    await waitFor(() => {
      expect(requests.filter(({ url }) => url.includes('preset=WIDE'))).toHaveLength(1)
    })
    const wideRequest = requests.find(({ url }) => url.includes('preset=WIDE'))
    expect(wideRequest.signal.aborted).toBe(false)
  })
})

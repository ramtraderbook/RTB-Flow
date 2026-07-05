/**
 * Tests for FlattenAllButton — panic button calling POST /flatten.
 *
 * Coverage:
 * - button visible+enabled while any session is running
 * - button disabled/hidden when no session is running
 * - click immediately POSTs /api/nautilus/live/flatten with no intermediate
 *   confirmation dialog
 * - shows an acknowledgement toast after the request resolves
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import FlattenAllButton from './FlattenAllButton'

function mockFetch(routes) {
  return vi.fn(async (url, init) => {
    const path = typeof url === 'string' ? url : url.toString()
    for (const [pattern, handler] of Object.entries(routes)) {
      if (path.includes(pattern)) {
        const result = typeof handler === 'function' ? handler(path, init) : handler
        return {
          ok: result.ok ?? true,
          status: result.status ?? 200,
          json: async () => result.body ?? result,
        }
      }
    }
    throw new Error(`No mock registered for ${path}`)
  })
}

describe('FlattenAllButton', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('is visible and enabled while a session is running', () => {
    render(<FlattenAllButton isSessionRunning />)
    expect(screen.getByRole('button', { name: 'Flatten All' })).not.toBeDisabled()
  })

  it('is disabled when no session is running', () => {
    render(<FlattenAllButton isSessionRunning={false} />)
    expect(screen.getByRole('button', { name: 'Flatten All' })).toBeDisabled()
  })

  it('clicking immediately POSTs /api/nautilus/live/flatten with no confirmation dialog', async () => {
    const user = userEvent.setup()
    const calls = []
    global.fetch = mockFetch({
      '/api/nautilus/live/flatten': (url, init) => {
        calls.push({ url, method: init?.method })
        return { status: 'flatten_requested' }
      },
    })

    render(<FlattenAllButton isSessionRunning />)
    await user.click(screen.getByRole('button', { name: 'Flatten All' }))

    await waitFor(() => {
      expect(calls).toHaveLength(1)
    })
    expect(calls[0].method).toBe('POST')
    // No confirmation dialog is shown — no extra "confirm"/"cancel" prompt.
    expect(screen.queryByText(/confirm/i)).not.toBeInTheDocument()
  })

  it('shows an acknowledgement after the flatten request resolves', async () => {
    const user = userEvent.setup()
    global.fetch = mockFetch({
      '/api/nautilus/live/flatten': { status: 'flatten_requested' },
    })

    render(<FlattenAllButton isSessionRunning />)
    await user.click(screen.getByRole('button', { name: 'Flatten All' }))

    expect(await screen.findByRole('status')).toHaveTextContent(/flatten signal sent/i)
  })

  it('shows an ERROR state (never green) when the fetch rejects', async () => {
    const user = userEvent.setup()
    global.fetch = vi.fn(async () => { throw new Error('network down') })

    render(<FlattenAllButton isSessionRunning />)
    await user.click(screen.getByRole('button', { name: 'Flatten All' }))

    const status = await screen.findByRole('status')
    expect(status).toHaveTextContent(/flatten failed/i)
    expect(status.style.color).not.toBe('rgb(74, 222, 128)') // #4ade80 success green
  })

  it('does NOT show success when the backend returns 200 {"status":"not_running"}', async () => {
    const user = userEvent.setup()
    global.fetch = mockFetch({
      '/api/nautilus/live/flatten': { status: 'not_running' },
    })

    render(<FlattenAllButton isSessionRunning />)
    await user.click(screen.getByRole('button', { name: 'Flatten All' }))

    const status = await screen.findByRole('status')
    expect(status).not.toHaveTextContent(/flatten signal sent/i)
    expect(status).toHaveTextContent(/flatten failed/i)
    expect(status.style.color).not.toBe('rgb(74, 222, 128)') // never green for a non-success ack
  })

  it('threads sessionId into the flatten POST as ?session_id=', async () => {
    const user = userEvent.setup()
    const calls = []
    global.fetch = mockFetch({
      '/api/nautilus/live/flatten': (url) => {
        calls.push(url)
        return { status: 'flatten_requested' }
      },
    })

    render(<FlattenAllButton isSessionRunning sessionId="momentum_long_001" />)
    await user.click(screen.getByRole('button', { name: 'Flatten All' }))

    await waitFor(() => {
      expect(calls).toHaveLength(1)
    })
    expect(calls[0]).toContain('session_id=momentum_long_001')
  })
})

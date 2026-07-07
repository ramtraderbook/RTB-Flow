/**
 * Tests for ControlBar — paper session start/stop UI.
 *
 * Coverage:
 * - Renders strategy options populated from /strategies fetch
 * - Start enabled + Stop disabled in idle state (offline)
 * - Start disabled when no strategy available
 * - Start disabled + Stop enabled in running state
 * - Clicking Start POSTs to /start with selected strategy
 * - Clicking Stop POSTs to /stop and shows "Deteniendo..."
 *
 * Strategy: mock global fetch, render ControlBar with state prop, assert DOM + calls.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import ControlBar from './ControlBar'

// ─── Helpers ─────────────────────────────────────────────────────────────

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

const STRATEGIES_RESPONSE = { strategies: ['momentum_long.yaml', 'absorption_fade.yaml'] }

// ─── Tests ────────────────────────────────────────────────────────────────

describe('ControlBar', () => {
  beforeEach(() => {
    global.fetch = mockFetch({
      '/api/nautilus/live/strategies': STRATEGIES_RESPONSE,
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders strategy options populated from /strategies fetch', async () => {
    render(<ControlBar state={null} />)
    expect(await screen.findByText('momentum_long.yaml')).toBeInTheDocument()
    expect(screen.getByText('absorption_fade.yaml')).toBeInTheDocument()
  })

  it('Start enabled and Stop disabled in idle (offline) state', async () => {
    render(<ControlBar state={null} />)
    // Wait for strategies to load — first one is auto-selected → Start becomes enabled
    await screen.findByText('momentum_long.yaml')
    expect(screen.getByRole('button', { name: 'Iniciar' })).not.toBeDisabled()
    expect(screen.getByRole('button', { name: 'Detener' })).toBeDisabled()
  })

  it('Start disabled when no strategy available (empty list)', async () => {
    global.fetch = mockFetch({
      '/api/nautilus/live/strategies': { strategies: [] },
    })
    render(<ControlBar state={null} />)
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Iniciar' })).toBeDisabled()
    })
  })

  it('Start disabled and Stop enabled when running', async () => {
    render(<ControlBar state={{ status: 'running' }} />)
    await screen.findByText('momentum_long.yaml')
    expect(screen.getByRole('button', { name: 'Iniciar' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Detener' })).not.toBeDisabled()
  })

  it('clicking Start POSTs to /start with the selected strategy', async () => {
    const user = userEvent.setup()
    const startCalls = []
    global.fetch = mockFetch({
      '/api/nautilus/live/strategies': { strategies: ['momentum_long.yaml'] },
      '/api/nautilus/live/start': (url, init) => {
        startCalls.push(JSON.parse(init.body))
        return { status: 'started', pid: 1234, strategy: 'momentum_long.yaml' }
      },
    })

    render(<ControlBar state={null} />)
    await screen.findByText('momentum_long.yaml')
    await user.click(screen.getByRole('button', { name: 'Iniciar' }))

    await waitFor(() => {
      expect(startCalls).toHaveLength(1)
      expect(startCalls[0].strategy).toBe('momentum_long.yaml')
    })
  })

  it('clicking Stop POSTs to /stop and shows "Deteniendo..."', async () => {
    const user = userEvent.setup()
    const stopCalls = []
    global.fetch = mockFetch({
      '/api/nautilus/live/strategies': STRATEGIES_RESPONSE,
      '/api/nautilus/live/stop': (url, init) => {
        stopCalls.push(init?.method)
        return { status: 'stop_requested' }
      },
    })

    render(<ControlBar state={{ status: 'running' }} />)
    await screen.findByText('momentum_long.yaml')

    await user.click(screen.getByRole('button', { name: 'Detener' }))

    expect(screen.getByText('Deteniendo...')).toBeInTheDocument()
    await waitFor(() => {
      expect(stopCalls).toHaveLength(1)
    })
  })

  it('shows inline error message when Start returns a non-OK response', async () => {
    const user = userEvent.setup()
    global.fetch = mockFetch({
      '/api/nautilus/live/strategies': { strategies: ['momentum_long.yaml'] },
      '/api/nautilus/live/start': () => ({
        ok: false,
        status: 409,
        body: { detail: 'Already running' },
      }),
    })

    render(<ControlBar state={null} />)
    await screen.findByText('momentum_long.yaml')
    await user.click(screen.getByRole('button', { name: 'Iniciar' }))

    expect(await screen.findByText('Already running')).toBeInTheDocument()
  })

  it('threads sessionId into Stop as ?session_id= (per-session targeting)', async () => {
    const user = userEvent.setup()
    const stopCalls = []
    global.fetch = mockFetch({
      '/api/nautilus/live/strategies': STRATEGIES_RESPONSE,
      '/api/nautilus/live/stop': (url) => {
        stopCalls.push(url)
        return { status: 'stop_requested' }
      },
    })

    render(<ControlBar state={{ status: 'running' }} sessionId="momentum_long_001" />)
    await screen.findByText('momentum_long.yaml')
    await user.click(screen.getByRole('button', { name: 'Detener' }))

    await waitFor(() => expect(stopCalls).toHaveLength(1))
    expect(stopCalls[0]).toContain('session_id=momentum_long_001')
  })

  it('sends X-RTB-Live-Token header on Start when token is set', async () => {
    const user = userEvent.setup()
    const startHeaders = []
    global.fetch = mockFetch({
      '/api/nautilus/live/strategies': { strategies: ['momentum_long.yaml'] },
      '/api/nautilus/live/start': (url, init) => {
        startHeaders.push(init?.headers)
        return { status: 'started' }
      },
    })

    render(<ControlBar state={null} token="secret-token" />)
    await screen.findByText('momentum_long.yaml')
    await user.click(screen.getByRole('button', { name: 'Iniciar' }))

    await waitFor(() => expect(startHeaders).toHaveLength(1))
    expect(startHeaders[0]['X-RTB-Live-Token']).toBe('secret-token')
  })

  it('sends X-RTB-Live-Token header on Stop when token is set', async () => {
    const user = userEvent.setup()
    const stopHeaders = []
    global.fetch = mockFetch({
      '/api/nautilus/live/strategies': STRATEGIES_RESPONSE,
      '/api/nautilus/live/stop': (url, init) => {
        stopHeaders.push(init?.headers)
        return { status: 'stop_requested' }
      },
    })

    render(<ControlBar state={{ status: 'running' }} token="secret-token" />)
    await screen.findByText('momentum_long.yaml')
    await user.click(screen.getByRole('button', { name: 'Detener' }))

    await waitFor(() => expect(stopHeaders).toHaveLength(1))
    expect(stopHeaders[0]['X-RTB-Live-Token']).toBe('secret-token')
  })

  it('shows an "unauthorized" message when Start returns 401', async () => {
    const user = userEvent.setup()
    global.fetch = mockFetch({
      '/api/nautilus/live/strategies': { strategies: ['momentum_long.yaml'] },
      '/api/nautilus/live/start': () => ({ ok: false, status: 401, body: {} }),
    })

    render(<ControlBar state={null} />)
    await screen.findByText('momentum_long.yaml')
    await user.click(screen.getByRole('button', { name: 'Iniciar' }))

    expect(await screen.findByText(/unauthorized/i)).toBeInTheDocument()
  })

  // ── W1: exit_wedged must be treated as ALIVE (Stop enabled, Start disabled) ──

  it('W1: Start disabled and Stop ENABLED when status is exit_wedged (backend keeps the node alive during a wedge)', async () => {
    render(<ControlBar state={{ status: 'exit_wedged' }} />)
    await screen.findByText('momentum_long.yaml')
    expect(screen.getByRole('button', { name: 'Iniciar' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Detener' })).not.toBeDisabled()
  })

  // ── W2: Stop failures other than 401 must not wedge the button forever ──

  it('W2: shows an error and resets "stopping" when Stop returns a non-401 error (e.g. 400 invalid session_id)', async () => {
    const user = userEvent.setup()
    global.fetch = mockFetch({
      '/api/nautilus/live/strategies': STRATEGIES_RESPONSE,
      '/api/nautilus/live/stop': () => ({
        ok: false,
        status: 400,
        body: { detail: 'Invalid session_id' },
      }),
    })

    render(<ControlBar state={{ status: 'running' }} sessionId="bogus" />)
    await screen.findByText('momentum_long.yaml')
    await user.click(screen.getByRole('button', { name: 'Detener' }))

    expect(await screen.findByText('Invalid session_id')).toBeInTheDocument()
    // The button must recover — not stay stuck on "Deteniendo..." forever.
    expect(screen.getByRole('button', { name: 'Detener' })).not.toBeDisabled()
    expect(screen.queryByText('Deteniendo...')).not.toBeInTheDocument()
  })

  it('W2: shows an error and resets "stopping" on a Stop network/fetch failure', async () => {
    const user = userEvent.setup()
    global.fetch = mockFetch({
      '/api/nautilus/live/strategies': STRATEGIES_RESPONSE,
      '/api/nautilus/live/stop': () => {
        throw new Error('network down')
      },
    })

    render(<ControlBar state={{ status: 'running' }} />)
    await screen.findByText('momentum_long.yaml')
    await user.click(screen.getByRole('button', { name: 'Detener' }))

    expect(await screen.findByText(/error de conexión/i)).toBeInTheDocument()
    expect(screen.queryByText('Deteniendo...')).not.toBeInTheDocument()
  })

  // ── JD round-2 NEW-3: Start must be disabled while a reconciliation_refused
  // diagnostic is showing — launching a paper session overwrites the legacy
  // singleton snapshot and destroys the only record of WHY mainnet refused. ──

  it('NEW-3: Start is DISABLED when status is reconciliation_refused (launching would erase the refusal diagnostic)', async () => {
    render(<ControlBar state={{ status: 'reconciliation_refused', reason: 'position mismatch' }} />)
    await screen.findByText('momentum_long.yaml')
    expect(screen.getByRole('button', { name: 'Iniciar' })).toBeDisabled()
  })

  it('NEW-3: Start stays ENABLED in the normal offline/stopped case (status: null/undefined)', async () => {
    render(<ControlBar state={null} />)
    await screen.findByText('momentum_long.yaml')
    expect(screen.getByRole('button', { name: 'Iniciar' })).not.toBeDisabled()
  })
})

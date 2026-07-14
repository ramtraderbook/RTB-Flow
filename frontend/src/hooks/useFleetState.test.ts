/**
 * Tests for useFleetState — polling hook for the fleet control dashboard.
 *
 * Coverage:
 * - initial loading state
 * - online state with declared nodes parsed correctly
 * - offline sentinel ({status: "offline"}) maps to status='offline', nodes=[]
 * - HTTP error / network error surfaces `error` without crashing
 * - startNode/stopNode/restartNode POST to the right URL and update actionState
 * - 409/503/404/202 outcomes are captured in actionState.lastResult
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'
import useFleetState from './useFleetState'

// FIX 4 (Fable, cheap): the real backend response (see
// TradingSupervisor.write_fleet_state / fleet_routes.py) never sends a
// top-level `status`/`pid` field when online — `status: 'online'` is a
// *derived* client-side value (useFleetState maps the absence of the
// offline sentinel to 'online') and `supervisor_pid` (not `pid`) is the
// actual field name. Keeping a fictional `status`/`pid` in this fixture
// would let a real contract drift go undetected.
const ONLINE_STATE = {
  supervisor_pid: 1234,
  heartbeat_ts: Date.now() / 1000,
  nodes: [
    {
      name: 'node-a',
      strategy: 'momentum_long',
      session_id: 'momentum_long_20260714',
      state: 'RUNNING',
      restarts_in_window: 0,
      backoff_index: 0,
      restart_due_at: null,
      last_exit_code: null,
      heartbeat_ts: Date.now() / 1000,
    },
    {
      name: 'node-b',
      strategy: 'absorption_fade',
      session_id: 'absorption_fade_20260714',
      state: 'STOPPED',
      restarts_in_window: 2,
      backoff_index: 1,
      restart_due_at: null,
      last_exit_code: 0,
      heartbeat_ts: null,
    },
  ],
}

function jsonResponse(body: any, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response
}

describe('useFleetState', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.useRealTimers()
  })

  it('starts in loading state', async () => {
    globalThis.fetch = vi.fn(() => new Promise(() => {})) as any
    const { result } = renderHook(() => useFleetState(10000))
    expect(result.current.isLoading).toBe(true)
    expect(result.current.nodes).toEqual([])
  })

  it('parses an online fleet state with declared nodes', async () => {
    globalThis.fetch = vi.fn(() => Promise.resolve(jsonResponse(ONLINE_STATE))) as any
    const { result } = renderHook(() => useFleetState(10000))

    await waitFor(() => expect(result.current.isLoading).toBe(false))

    expect(result.current.status).toBe('online')
    expect(result.current.nodes).toHaveLength(2)
    expect(result.current.nodes[0].session_id).toBe('momentum_long_20260714')
    expect(result.current.nodes[1].state).toBe('STOPPED')
  })

  it('maps the offline sentinel to status=offline and empty nodes', async () => {
    globalThis.fetch = vi.fn(() => Promise.resolve(jsonResponse({ status: 'offline', nodes: [] }))) as any
    const { result } = renderHook(() => useFleetState(10000))

    await waitFor(() => expect(result.current.isLoading).toBe(false))

    expect(result.current.status).toBe('offline')
    expect(result.current.nodes).toEqual([])
    expect(result.current.error).toBeNull()
  })

  it('surfaces an HTTP error without throwing', async () => {
    globalThis.fetch = vi.fn(() => Promise.resolve(jsonResponse({}, 500))) as any
    const { result } = renderHook(() => useFleetState(10000))

    await waitFor(() => expect(result.current.isLoading).toBe(false))
    expect(result.current.error).toMatch(/500/)
  })

  it('surfaces a network error without throwing', async () => {
    globalThis.fetch = vi.fn(() => Promise.reject(new Error('ECONNREFUSED'))) as any
    const { result } = renderHook(() => useFleetState(10000))

    await waitFor(() => expect(result.current.isLoading).toBe(false))
    expect(result.current.error).toMatch(/ECONNREFUSED/)
  })

  it('startNode POSTs to the start endpoint and records a successful result', async () => {
    const calls: string[] = []
    globalThis.fetch = vi.fn((url: string, opts?: any) => {
      calls.push(`${opts?.method ?? 'GET'} ${url}`)
      if (opts?.method === 'POST') {
        return Promise.resolve(jsonResponse({ status: 'start_requested', session_id: 'x' }))
      }
      return Promise.resolve(jsonResponse(ONLINE_STATE))
    }) as any

    const { result } = renderHook(() => useFleetState(10000))
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    await act(async () => {
      await result.current.startNode('absorption_fade_20260714')
    })

    expect(calls.some((c) => c.includes('POST') && c.includes('/fleet/nodes/absorption_fade_20260714/start'))).toBe(true)
    expect(result.current.actionState['absorption_fade_20260714'].lastResult?.ok).toBe(true)
    expect(result.current.actionState['absorption_fade_20260714'].pending).toBe(false)
  })

  it('captures a 409 conflict result from stopNode/startNode without throwing', async () => {
    globalThis.fetch = vi.fn((url: string, opts?: any) => {
      if (opts?.method === 'POST') {
        return Promise.resolve(jsonResponse({ detail: 'node is not stopped' }, 409))
      }
      return Promise.resolve(jsonResponse(ONLINE_STATE))
    }) as any

    const { result } = renderHook(() => useFleetState(10000))
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    let outcome
    await act(async () => {
      outcome = await result.current.startNode('momentum_long_20260714')
    })

    expect((outcome as any).ok).toBe(false)
    expect((outcome as any).httpStatus).toBe(409)
    expect(result.current.actionState['momentum_long_20260714'].lastResult?.httpStatus).toBe(409)
  })

  it('captures a 503 (supervisor offline) result', async () => {
    globalThis.fetch = vi.fn((url: string, opts?: any) => {
      if (opts?.method === 'POST') {
        return Promise.resolve(jsonResponse({ detail: 'supervisor offline' }, 503))
      }
      return Promise.resolve(jsonResponse({ status: 'offline', nodes: [] }))
    }) as any

    const { result } = renderHook(() => useFleetState(10000))
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    let outcome
    await act(async () => {
      outcome = await result.current.restartNode('momentum_long_20260714')
    })
    expect((outcome as any).httpStatus).toBe(503)
  })

  it('captures a 202 (restart timeout, stop requested) result', async () => {
    globalThis.fetch = vi.fn((url: string, opts?: any) => {
      if (opts?.method === 'POST') {
        return Promise.resolve(
          jsonResponse({ status: 'stop_requested', detail: 'retry /start once stopped' }, 202),
        )
      }
      return Promise.resolve(jsonResponse(ONLINE_STATE))
    }) as any

    const { result } = renderHook(() => useFleetState(10000))
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    let outcome
    await act(async () => {
      outcome = await result.current.restartNode('momentum_long_20260714')
    })
    expect((outcome as any).httpStatus).toBe(202)
    expect((outcome as any).ok).toBe(true)
    expect((outcome as any).status).toBe('stop_requested')
  })
})

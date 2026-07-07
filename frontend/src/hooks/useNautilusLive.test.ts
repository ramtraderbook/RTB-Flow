/**
 * Tests for useNautilusLive — exercises the REAL WS transport logic
 * (handleMessage / connect), not a hand-fed prop.
 *
 * JD round-2 NEW-1 fix verification: the backend now sends the snapshot
 * frame `{"type": "snapshot", "data": {...}}` for a `reconciliation_refused`
 * status (previously it collapsed to `{"type": "offline"}`, which the WS
 * transport turned into `state: null` — hiding the refusal reason). This
 * test proves the hook's `handleMessage` delivers ANY `snapshot` frame
 * (including a reconciliation_refused one) as `state`, unmodified, and
 * that an `offline` frame still resets `state` to null — i.e. the fix is
 * verified end-to-end through the actual transport code path, not just
 * via a mocked hook return value handed straight to a component.
 *
 * A minimal fake WebSocket replaces the global constructor so the hook's
 * `connect()` / `onmessage` wiring runs for real.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'
import useNautilusLive from './useNautilusLive'

class FakeWebSocket {
  static instances: FakeWebSocket[] = []
  url: string
  onopen: (() => void) | null = null
  onmessage: ((event: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  closed = false

  constructor(url: string) {
    this.url = url
    FakeWebSocket.instances.push(this)
  }

  // Test helper — simulate the server pushing a frame down the wire.
  emit(payload: unknown) {
    this.onmessage?.({ data: JSON.stringify(payload) })
  }

  close() {
    this.closed = true
    this.onclose?.()
  }
}

describe('useNautilusLive — real WS transport', () => {
  beforeEach(() => {
    FakeWebSocket.instances = []
    // @ts-expect-error — test double replaces the global WebSocket constructor
    global.WebSocket = FakeWebSocket
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('delivers a reconciliation_refused snapshot frame as `state` (WS no longer masks it as offline)', async () => {
    const { result } = renderHook(() => useNautilusLive())

    await waitFor(() => expect(FakeWebSocket.instances.length).toBe(1))
    const ws = FakeWebSocket.instances[0]

    act(() => {
      ws.onopen?.()
    })

    const refusedSnapshot = {
      status: 'reconciliation_refused',
      strategy: 'momentum_long.yaml',
      mode: 'mainnet',
      reason: 'position mismatch',
      persisted_position: { side: 'long' },
      portfolio: 'OPEN',
      heartbeat_ts: Date.now(),
    }

    act(() => {
      ws.emit({ type: 'snapshot', data: refusedSnapshot })
    })

    await waitFor(() => {
      expect(result.current.state).not.toBeNull()
      expect(result.current.state.status).toBe('reconciliation_refused')
      expect(result.current.state.reason).toBe('position mismatch')
    })
  })

  it('still resets state to null on an explicit offline frame (orphan/dead snapshot)', async () => {
    const { result } = renderHook(() => useNautilusLive())

    await waitFor(() => expect(FakeWebSocket.instances.length).toBe(1))
    const ws = FakeWebSocket.instances[0]

    act(() => {
      ws.onopen?.()
      ws.emit({ type: 'snapshot', data: { status: 'running' } })
    })

    await waitFor(() => expect(result.current.state?.status).toBe('running'))

    act(() => {
      ws.emit({ type: 'offline' })
    })

    await waitFor(() => expect(result.current.state).toBeNull())
  })
})

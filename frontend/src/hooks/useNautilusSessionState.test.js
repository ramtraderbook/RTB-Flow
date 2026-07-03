/**
 * Tests for useNautilusSessionState — session-switch fetch-race fix (FIX 3).
 *
 * The hook uses a per-effect `active` flag (not the shared mountedRef) to
 * cancel in-flight fetches when sessionId changes.  These tests verify that
 * stale data from a previous session never leaks into the state when the hook
 * switches to a new sessionId.
 *
 * JSDOM environment (via vitest jsdom): fetch is mocked per-test.
 * window.location.hostname defaults to '' in jsdom so BASE_URL resolves to
 * http://:8000 — that's fine for testing because we mock fetch entirely.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import useNautilusSessionState from './useNautilusSessionState'

// ── Helpers ───────────────────────────────────────────────────────────────────

/**
 * Build a fetch mock that returns a deferred response for a given url suffix.
 * Returns { fetchMock, resolve(data), reject(err) } for the deferred request.
 * All other fetch calls return a plain 200 json response with { status: 'idle' }.
 */
function deferredFetch(urlSuffix) {
  let _resolve
  let _reject
  const deferred = new Promise((res, rej) => {
    _resolve = res
    _reject = rej
  })

  const fetchMock = vi.fn((url) => {
    if (url.includes(urlSuffix)) {
      return deferred
    }
    // Other sessions: instant 200 non-running response
    return Promise.resolve({
      ok: true,
      json: async () => ({ status: 'idle', session: 'other' }),
    })
  })

  return {
    fetchMock,
    resolve: (data) =>
      _resolve({ ok: true, json: async () => data }),
    reject: (err) => _reject(err),
  }
}

// ── Tests ─────────────────────────────────────────────────────────────────────

describe('useNautilusSessionState — session-switch race (FIX 3)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('stale fetch for previous session does not overwrite state after session switch', async () => {
    const { fetchMock, resolve: resolveA } = deferredFetch('session_a')
    global.fetch = fetchMock

    const { result, rerender } = renderHook(
      ({ sid }) => useNautilusSessionState(sid),
      { initialProps: { sid: 'session_a' } },
    )

    // Switch to session_b before session_a's fetch resolves
    await act(async () => {
      rerender({ sid: 'session_b' })
      // Let the new effect start (microtask tick)
      await Promise.resolve()
    })

    // Now resolve session_a's in-flight fetch with its data
    await act(async () => {
      resolveA({ status: 'running', session: 'a', strategy: 'old_strategy' })
      await Promise.resolve()
    })

    // State must NOT contain session_a's data
    expect(result.current.state?.session).not.toBe('a')
    expect(result.current.state?.strategy).not.toBe('old_strategy')
  })

  it('cleanup sets active to false so in-flight fetch is cancelled on sessionId change', async () => {
    // This is a structural test: the per-effect flag must cause any fetch
    // resolving after cleanup to be silently dropped.
    let capturedActive = null

    const fetchMock = vi.fn(async () => {
      // Simulate a slow fetch: let the test control when it returns
      await new Promise((res) => setTimeout(res, 1000))
      return { ok: true, json: async () => ({ status: 'running', session: 'a' }) }
    })
    global.fetch = fetchMock

    const { result, rerender } = renderHook(
      ({ sid }) => useNautilusSessionState(sid),
      { initialProps: { sid: 'session_a' } },
    )

    // Switch session before the slow fetch completes
    await act(async () => {
      rerender({ sid: null })
      await Promise.resolve()
    })

    // Advance timers to let the slow fetch complete
    await act(async () => {
      vi.advanceTimersByTime(2000)
      await Promise.resolve()
    })

    // With null sessionId, state resets to null; the in-flight fetch for
    // session_a must not have applied its data
    expect(result.current.state).toBeNull()
    expect(result.current.isConnected).toBe(false)
  })

  it('returns null state and isConnected false when sessionId is null', () => {
    global.fetch = vi.fn()

    const { result } = renderHook(() => useNautilusSessionState(null))

    expect(result.current.state).toBeNull()
    expect(result.current.isConnected).toBe(false)
    // fetch must not have been called (no polling for null sessionId)
    expect(global.fetch).not.toHaveBeenCalled()
  })
})

describe('useNautilusSessionState — keepOffline option (JD R3 FIX 1)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('with keepOffline: true, an offline snapshot is exposed as state (trade_history readable)', async () => {
    global.fetch = vi.fn(async () => ({
      ok: true,
      json: async () => ({ status: 'offline', trade_history: [{ id: 1 }] }),
    }))

    const { result } = renderHook(() =>
      useNautilusSessionState('stopped_session', { keepOffline: true }),
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(result.current.state).not.toBeNull()
    expect(result.current.state.trade_history).toEqual([{ id: 1 }])
  })

  it('with keepOffline: false (default), an offline snapshot is nulled to the waiting placeholder', async () => {
    global.fetch = vi.fn(async () => ({
      ok: true,
      json: async () => ({ status: 'offline', trade_history: [{ id: 1 }] }),
    }))

    const { result } = renderHook(() => useNautilusSessionState('stopped_session'))

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(result.current.state).toBeNull()
  })
})

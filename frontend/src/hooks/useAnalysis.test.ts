/**
 * Tests for useAnalysis — non-reentrant polling fix (FIX 2).
 *
 * The old implementation used `setInterval` with an async callback: if the
 * backend's /api/analysis/status endpoint took longer than the 5s interval,
 * requests would queue up and fire concurrently. The fix uses a recursive
 * setTimeout with an in-flight guard so the next poll is only scheduled once
 * the previous one settles.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import useAnalysis from './useAnalysis'

describe('analysis endpoint profile', () => {
  afterEach(() => { vi.unstubAllEnvs(); vi.resetModules(); vi.restoreAllMocks() })

  it.each([['lab', '/api/analysis/status'], ['data', 'http://localhost:8000/api/analysis/status'], ['', 'http://localhost:8000/api/analysis/status']])(
    'routes %s profile to %s', async (profile, expected) => {
      vi.stubEnv('VITE_APP_PROFILE', profile)
      vi.resetModules()
      const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue({ ok: false } as Response)
      const { default: hook } = await import('./useAnalysis')
      const { unmount } = renderHook(() => hook())
      expect(fetchMock.mock.calls.map(call => call[0])).toContain(expected)
      unmount()
    },
  )
})

function deferred() {
  let _resolve: (v: any) => void
  const promise = new Promise((res) => { _resolve = res })
  // resolve(data) settles the fetch() promise with a Response-shaped object,
  // matching how the hook consumes it (res.ok / await res.json()).
  return { promise, resolve: (data: any) => _resolve({ ok: true, json: async () => data }) }
}

describe('useAnalysis — non-reentrant polling (FIX 2)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('never issues a second /status request while the previous one is still in flight', async () => {
    const statusDeferreds: ReturnType<typeof deferred>[] = []

    globalThis.fetch = vi.fn((url: string) => {
      if (url.includes('/api/analysis/status')) {
        const d = deferred()
        statusDeferreds.push(d)
        return d.promise as any
      }
      if (url.includes('/api/analysis/last')) {
        return Promise.resolve({ ok: true, json: async () => ({}) }) as any
      }
      if (url.includes('/api/analysis/history')) {
        return Promise.resolve({ ok: true, json: async () => [] }) as any
      }
      if (url.includes('/api/analysis/models')) {
        return Promise.resolve({ ok: true, json: async () => ({ models: [], default: null }) }) as any
      }
      return Promise.resolve({ ok: true, json: async () => ({}) }) as any
    }) as any

    renderHook(() => useAnalysis())

    // Let the mount effect run and issue the first /status call (mount check).
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(statusDeferreds.length).toBe(1)

    // Resolve the mount status check with in_progress: true → triggers startPolling(),
    // whose first `tick()` immediately issues a second /status call.
    await act(async () => {
      statusDeferreds[0].resolve({ in_progress: true })
      // Several microtask hops: fetch resolve -> .then(r.ok?r.json():null) ->
      // await json -> .then(data => startPolling()) -> tick() -> fetch(...).
      for (let i = 0; i < 8; i++) await Promise.resolve()
    })

    expect(statusDeferreds.length).toBe(2)

    // Advance well past several 5s intervals while the second /status call is
    // still unresolved (in-flight). With the old setInterval implementation
    // this would have queued up multiple overlapping requests; with the fix,
    // no new /status call should be issued until the in-flight one settles.
    await act(async () => {
      vi.advanceTimersByTime(20000)
      await Promise.resolve()
    })

    expect(statusDeferreds.length).toBe(2)

    // Now resolve the second call (still in progress) — only after this
    // settles should the next poll be scheduled (and only fire after the
    // 5s timeout elapses).
    await act(async () => {
      statusDeferreds[1].resolve({ in_progress: true })
      await Promise.resolve()
      await Promise.resolve()
    })

    // Next tick not scheduled to fire yet (timeout hasn't elapsed)
    expect(statusDeferreds.length).toBe(2)

    await act(async () => {
      vi.advanceTimersByTime(5000)
      await Promise.resolve()
    })

    expect(statusDeferreds.length).toBe(3)
  })
})

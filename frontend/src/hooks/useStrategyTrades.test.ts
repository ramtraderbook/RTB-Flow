/**
 * Tests for useStrategyTrades — fetch race fix (FIX 1).
 *
 * Both fetchTrades and fetchStats are abortable via the same AbortController
 * per effect. Verifies:
 *   1. A stale fetchStats response (e.g. resolved after strategyId changed)
 *      never overwrites the current stats.
 *   2. `loading` reflects only the vigent (non-aborted) effect — a slow,
 *      cancelled effect's `finally` must not stomp `loading=false` over a
 *      newer effect's `loading=true`.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import useStrategyTrades from './useStrategyTrades'

function deferred() {
  let _resolve: (v: any) => void
  let _reject: (e: any) => void
  const promise = new Promise((res, rej) => { _resolve = res; _reject = rej })
  return { promise, resolve: (v: any) => _resolve(v), reject: (e: any) => _reject(e) }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('useStrategyTrades — fetch race fix (FIX 1)', () => {
  it('stale fetchStats response for a previous strategyId does not overwrite current stats', async () => {
    const statsA = deferred()
    const statsB = { total_trades: 99, win_rate: 55 }

    globalThis.fetch = vi.fn((url: string, opts?: any) => {
      if (url.includes('/trades/stats')) {
        if (url.includes('/strategies/A/')) {
          // Reject when aborted, matching real fetch behaviour
          opts?.signal?.addEventListener?.('abort', () => {
            statsA.reject(Object.assign(new Error('aborted'), { name: 'AbortError' }))
          })
          return statsA.promise
        }
        if (url.includes('/strategies/B/')) {
          return Promise.resolve({ ok: true, json: async () => statsB })
        }
      }
      // trades list — instant empty response
      return Promise.resolve({ ok: true, json: async () => ({ trades: [], total: 0 }) })
    }) as any

    const { result, rerender } = renderHook(
      ({ id }) => useStrategyTrades(id),
      { initialProps: { id: 'A' } },
    )

    // Switch to strategy B before A's stats resolve
    await act(async () => {
      rerender({ id: 'B' })
      await Promise.resolve()
    })

    // Wait for B's stats fetch to resolve
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(result.current.stats).toEqual(statsB)

    // Now resolve A's stale stats — must NOT overwrite B's stats
    await act(async () => {
      statsA.resolve({ total_trades: 1, win_rate: 1 })
      await Promise.resolve()
    })

    expect(result.current.stats).toEqual(statsB)
  })

  it('loading reflects only the vigent effect (a cancelled slow fetch does not clear loading early)', async () => {
    const slowTrades = deferred()

    globalThis.fetch = vi.fn((url: string, opts?: any) => {
      if (url.includes('/trades/stats')) {
        return Promise.resolve({ ok: true, json: async () => ({}) })
      }
      // First call (strategy A) is slow; abort makes it reject
      if (url.includes('/strategies/A/')) {
        opts?.signal?.addEventListener?.('abort', () => {
          slowTrades.reject(Object.assign(new Error('aborted'), { name: 'AbortError' }))
        })
        return slowTrades.promise
      }
      // Second call (strategy B) resolves fast
      return Promise.resolve({ ok: true, json: async () => ({ trades: [{ id: 1 }], total: 1 }) })
    }) as any

    const { result, rerender } = renderHook(
      ({ id }) => useStrategyTrades(id),
      { initialProps: { id: 'A' } },
    )

    expect(result.current.loading).toBe(true)

    // Switch to B before A's slow fetch resolves — this aborts A's controller
    await act(async () => {
      rerender({ id: 'B' })
      await Promise.resolve()
      await Promise.resolve()
    })

    // B's fetch already resolved — loading must be false now
    expect(result.current.loading).toBe(false)

    // A's aborted fetch settles afterwards (rejected) — must not affect loading
    await act(async () => {
      await Promise.resolve()
    })

    expect(result.current.loading).toBe(false)
  })
})

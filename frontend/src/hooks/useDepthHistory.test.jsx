/**
 * Tests for the useDepthHistory module-level ring buffer — the core logic
 * behind the LiquidityHeatmap. Seeds the store directly (`useStore.setState`)
 * following the DomTable.test.jsx pattern, and drives the sampling throttle
 * with Vitest fake timers.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import useDepthHistory, { __resetDepthHistoryForTest } from './useDepthHistory'
import useStore from './useStore'

const price = (last) => ({ last, mark: last, funding_rate: 0, next_funding: 0 })

function dom(bids, asks) {
  return { bids, asks, bid_total: 0, ask_total: 0, ratio: 0 }
}

beforeEach(() => {
  __resetDepthHistoryForTest()
  vi.useFakeTimers()
  useStore.setState({ connected: true, price: price(100000), dom: dom([], []) })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useDepthHistory — ring buffer', () => {
  it('produces exactly one column with summed bid/ask qty per bucket after sampleIntervalMs', () => {
    const { result } = renderHook(() => useDepthHistory({ sampleIntervalMs: 1000, maxCols: 10, bucketSize: 100 }))

    act(() => {
      vi.advanceTimersByTime(1000)
      useStore.setState({
        dom: dom(
          [
            ['100010', '1.5'],
            ['100040', '2.0'],
          ],
          [
            ['100110', '0.5'],
          ],
        ),
      })
    })

    expect(result.current.columns.length).toBe(1)
    const col = result.current.columns[0]
    // 100010 and 100040 both floor to the 100000 bucket → summed.
    const bucket100000 = col.buckets.get(100000)
    expect(bucket100000.bid).toBeCloseTo(3.5)
    const bucket100100 = col.buckets.get(100100)
    expect(bucket100100.ask).toBeCloseTo(0.5)
  })

  it('throttles two updates within sampleIntervalMs into a single column', () => {
    const { result } = renderHook(() => useDepthHistory({ sampleIntervalMs: 1000, maxCols: 10, bucketSize: 100 }))

    act(() => {
      vi.advanceTimersByTime(1000)
      useStore.setState({ dom: dom([['100010', '1']], []) })
    })
    act(() => {
      vi.advanceTimersByTime(200)
      useStore.setState({ dom: dom([['100020', '1']], []) })
    })

    expect(result.current.columns.length).toBe(1)
  })

  it('skips NaN and malformed entries without throwing', () => {
    const { result } = renderHook(() => useDepthHistory({ sampleIntervalMs: 1000, maxCols: 10, bucketSize: 100 }))

    expect(() => {
      act(() => {
        vi.advanceTimersByTime(1000)
        useStore.setState({
          dom: dom(
            [
              ['100010', '1.5'],
              [null, null],
              null,
              ['not-a-number', '1'],
            ],
            [],
          ),
        })
      })
    }).not.toThrow()

    expect(result.current.columns.length).toBe(1)
    expect(result.current.columns[0].buckets.get(100000).bid).toBeCloseTo(1.5)
  })

  it('caps the buffer at MAX_COLS (1200) when fed more samples', () => {
    const { result } = renderHook(() => useDepthHistory({ sampleIntervalMs: 1000, maxCols: 2000, bucketSize: 100 }))

    for (let i = 0; i < 1210; i++) {
      act(() => {
        vi.advanceTimersByTime(1000)
        useStore.setState({ dom: dom([['100010', String(1 + i)]], []) })
      })
    }

    expect(result.current.columns.length).toBe(1200)
  })

  it('resets the buffer when bucketSize changes, but not when maxCols (window) changes', () => {
    const { result, rerender } = renderHook(
      ({ bucketSize, maxCols }) => useDepthHistory({ sampleIntervalMs: 1000, maxCols, bucketSize }),
      { initialProps: { bucketSize: 100, maxCols: 10 } },
    )

    act(() => {
      vi.advanceTimersByTime(1000)
      useStore.setState({ dom: dom([['100010', '1']], []) })
    })
    expect(result.current.columns.length).toBe(1)

    // Window change — history preserved.
    rerender({ bucketSize: 100, maxCols: 20 })
    expect(result.current.columns.length).toBe(1)

    // Bucket size change — history reset.
    rerender({ bucketSize: 500, maxCols: 20 })
    expect(result.current.columns.length).toBe(0)
  })

  it('persists the buffer across unmount/remount (module singleton survives)', () => {
    const { result, unmount } = renderHook(() =>
      useDepthHistory({ sampleIntervalMs: 1000, maxCols: 10, bucketSize: 100 }),
    )

    act(() => {
      vi.advanceTimersByTime(1000)
      useStore.setState({ dom: dom([['100010', '1']], []) })
    })
    expect(result.current.columns.length).toBe(1)

    unmount()

    const { result: result2 } = renderHook(() =>
      useDepthHistory({ sampleIntervalMs: 1000, maxCols: 10, bucketSize: 100 }),
    )
    expect(result2.current.columns.length).toBe(1)
  })
})

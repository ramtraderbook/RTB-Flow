/**
 * Tests for the useDepthHistory module-level ring buffer — the core logic
 * behind the LiquidityHeatmap. Seeds the store directly (`useStore.setState`)
 * following the DomTable.test.jsx pattern, and drives the sampling throttle
 * with Vitest fake timers.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import useDepthHistory, {
  __resetDepthHistoryForTest,
  seedDepthHistory,
  columnFromApiRow,
} from './useDepthHistory'
import useStore from './useStore'

/** Build a Column directly for seeding tests. */
function seedCol(ts, price, buckets) {
  const m = new Map()
  for (const [k, v] of Object.entries(buckets)) m.set(Number(k), v)
  return { ts, price, buckets: m }
}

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

describe('useDepthHistory — historical seeding', () => {
  it('prepends seeded columns before live ones and bumps revision', () => {
    const { result } = renderHook(() =>
      useDepthHistory({ sampleIntervalMs: 1000, maxCols: 10, bucketSize: 100 }),
    )

    // Live sample first.
    act(() => {
      vi.advanceTimersByTime(1000)
      useStore.setState({ dom: dom([['100010', '1']], []) })
    })
    expect(result.current.columns.length).toBe(1)
    const liveTs = result.current.columns[0].ts
    const revBefore = result.current.revision

    // Seed older history — must land in FRONT of the live column.
    act(() => {
      seedDepthHistory(100, [
        seedCol(1000, 100000, { 100000: { bid: 3, ask: 3 } }),
        seedCol(2000, 100050, { 100000: { bid: 1, ask: 4 } }),
      ])
    })

    expect(result.current.columns.length).toBe(3)
    expect(result.current.columns[0].ts).toBe(1000)
    expect(result.current.columns[1].ts).toBe(2000)
    expect(result.current.columns[2].ts).toBe(liveTs)
    expect(result.current.revision).toBeGreaterThan(revBefore)
  })

  it('ignores a duplicate seed for the same bucket size (no doubling)', () => {
    const { result } = renderHook(() =>
      useDepthHistory({ sampleIntervalMs: 1000, maxCols: 10, bucketSize: 100 }),
    )

    const cols = [
      seedCol(1000, 100000, { 100000: { bid: 3, ask: 3 } }),
      seedCol(2000, 100050, { 100000: { bid: 1, ask: 4 } }),
    ]

    act(() => seedDepthHistory(100, cols))
    expect(result.current.columns.length).toBe(2)

    act(() => seedDepthHistory(100, cols))
    expect(result.current.columns.length).toBe(2)
  })

  it('ignores a stale seed whose bucket size != current module bucket size', () => {
    const { result } = renderHook(() =>
      useDepthHistory({ sampleIntervalMs: 1000, maxCols: 10, bucketSize: 100 }),
    )

    act(() => seedDepthHistory(500, [seedCol(1000, 100000, { 100000: { bid: 1, ask: 1 } })]))
    expect(result.current.columns.length).toBe(0)
  })

  it('re-seeds after switching bucket size away and back', () => {
    const { result, rerender } = renderHook(
      ({ bucketSize }) => useDepthHistory({ sampleIntervalMs: 1000, maxCols: 10, bucketSize }),
      { initialProps: { bucketSize: 100 } },
    )

    act(() => seedDepthHistory(100, [seedCol(1000, 100000, { 100000: { bid: 1, ask: 1 } })]))
    expect(result.current.columns.length).toBe(1)

    // Leave 100 → buffer resets, seeded flag for 100 clears.
    rerender({ bucketSize: 500 })
    expect(result.current.columns.length).toBe(0)

    // Return to 100 → empty buffer, may re-seed.
    rerender({ bucketSize: 100 })
    act(() => seedDepthHistory(100, [seedCol(3000, 100000, { 100000: { bid: 2, ask: 2 } })]))
    expect(result.current.columns.length).toBe(1)
    expect(result.current.columns[0].ts).toBe(3000)
  })

  it('columnFromApiRow parses string bucket keys and skips null-mid / empty rows', () => {
    const col = columnFromApiRow({
      ts: 1717200000000,
      mid: 100350.0,
      buckets: { '100000.0': { bid: 3, ask: 3 }, '101000.0': { bid: 0, ask: 4 } },
      gap: false,
    })
    expect(col).not.toBeNull()
    expect(col.price).toBe(100350.0)
    expect(col.buckets.get(100000).bid).toBeCloseTo(3)
    expect(col.buckets.get(101000).ask).toBeCloseTo(4)

    // null mid → skipped
    expect(columnFromApiRow({ ts: 1, mid: null, buckets: { '100000.0': { bid: 1, ask: 1 } } })).toBeNull()
    // empty buckets → skipped
    expect(columnFromApiRow({ ts: 1, mid: 100000, buckets: {} })).toBeNull()
  })
})

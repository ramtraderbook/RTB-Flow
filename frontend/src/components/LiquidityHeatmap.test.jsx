/**
 * Tests for LiquidityHeatmap — jsdom canvas is a stub, so we assert
 * container/empty-state/controls presence rather than pixel output.
 */
import { describe, it, expect, beforeAll, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import LiquidityHeatmap, { tradeToXY, tradeRadius, cellFromXY, mapTsToX } from './LiquidityHeatmap'
import DomPanel from './DomPanel'
import useStore from '../hooks/useStore'
import { __resetDepthHistoryForTest } from '../hooks/useDepthHistory'

const emptyDom = { bids: [], asks: [], bid_total: 0, ask_total: 0, ratio: 0 }

// The heatmap's ResizeObserver is now mount-scoped (created unconditionally,
// independent of whether data has arrived yet) — jsdom has no native
// ResizeObserver, so polyfill it for these tests.
beforeAll(() => {
  global.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
})

describe('LiquidityHeatmap', () => {
  it('shows the empty state while the ring buffer has no columns', () => {
    useStore.setState({ connected: true, price: { last: 100000, mark: 100000, funding_rate: 0, next_funding: 0 }, dom: emptyDom })
    render(<LiquidityHeatmap />)
    expect(screen.getByText(/Accumulating liquidity/i)).toBeInTheDocument()
  })

  it('renders the window, bucket and scale controls', () => {
    useStore.setState({ connected: true, price: { last: 100000, mark: 100000, funding_rate: 0, next_funding: 0 }, dom: emptyDom })
    render(<LiquidityHeatmap />)
    expect(screen.getByRole('group', { name: 'window' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'bucket' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'scale' })).toBeInTheDocument()
    expect(screen.getByText('2m')).toBeInTheDocument()
    expect(screen.getByText('$100')).toBeInTheDocument()
    expect(screen.getByText('log')).toBeInTheDocument()
  })

  it('shows a "stale" hint when disconnected', () => {
    useStore.setState({ connected: false, price: { last: 100000, mark: 100000, funding_rate: 0, next_funding: 0 }, dom: emptyDom })
    render(<LiquidityHeatmap />)
    expect(screen.getByText('stale')).toBeInTheDocument()
  })
})

// ── Redraw regression (C1) ─────────────────────────────────────────────
//
// Proves the canvas actually repaints on subsequent samples, not just the
// first one. Pre-C1 fix, the redraw effect keyed only on `columns` array
// identity — the module singleton mutates that array in place (push, never
// reassigns) while `columns.length <= maxCols`, so React's Object.is check
// saw no change after the first sample and the effect never re-fired: this
// assertion (draw call count strictly increasing across samples) FAILS
// against that code and PASSES once the redraw effect/callback also key on
// the `revision` counter (bumped on every append), which changes every
// sample regardless of array identity.
//
// jsdom's canvas is a stub with no real pixel backend, so we spy on
// `getContext` to return a fake 2D context whose draw methods are
// `vi.fn()`, and stub the container's clientWidth/clientHeight (both 0 by
// default in jsdom, which would make `draw()` early-return) via a
// prototype getter override.
describe('LiquidityHeatmap — canvas redraw on new samples (C1 regression)', () => {
  let ctxSpy
  let widthSpy
  let heightSpy

  beforeEach(() => {
    __resetDepthHistoryForTest()
    vi.useFakeTimers()

    ctxSpy = {
      clearRect: vi.fn(),
      fillRect: vi.fn(),
      setTransform: vi.fn(),
      beginPath: vi.fn(),
      moveTo: vi.fn(),
      lineTo: vi.fn(),
      stroke: vi.fn(),
      fillText: vi.fn(),
      save: vi.fn(),
      restore: vi.fn(),
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 0,
      font: '',
      textAlign: '',
      textBaseline: '',
    }
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(ctxSpy)

    // jsdom reports 0x0 for clientWidth/clientHeight — draw() early-returns
    // on that, so give every element a non-zero size for this test.
    widthSpy = vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(400)
    heightSpy = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(200)

    useStore.setState({
      connected: true,
      price: { last: 100000, mark: 100000, funding_rate: 0, next_funding: 0 },
      dom: emptyDom,
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    // The ring buffer is a module singleton shared across the whole test
    // file — without this, the columns accumulated here would leak into
    // later tests (e.g. the DomPanel "empty state" assertions).
    __resetDepthHistoryForTest()
  })

  it('redraws (clearRect call count strictly increases) on each subsequent sample', () => {
    render(<LiquidityHeatmap />)

    // First sample — produces the first column, canvas mounts and draws once.
    act(() => {
      vi.advanceTimersByTime(1000)
      useStore.setState({ dom: { bids: [['100010', '1.5']], asks: [], bid_total: 0, ask_total: 0, ratio: 0 } })
    })
    const countAfterFirst = ctxSpy.clearRect.mock.calls.length
    expect(countAfterFirst).toBeGreaterThan(0)

    // Second sample — must trigger another redraw even though the
    // `columns` array reference from the module singleton may be unchanged
    // (buffer still below its window size).
    act(() => {
      vi.advanceTimersByTime(1000)
      useStore.setState({ dom: { bids: [['100020', '2']], asks: [], bid_total: 0, ask_total: 0, ratio: 0 } })
    })
    const countAfterSecond = ctxSpy.clearRect.mock.calls.length
    expect(countAfterSecond).toBeGreaterThan(countAfterFirst)

    // Third sample — same assertion, confirms it's not a one-off double-draw.
    act(() => {
      vi.advanceTimersByTime(1000)
      useStore.setState({ dom: { bids: [['100030', '3']], asks: [], bid_total: 0, ask_total: 0, ratio: 0 } })
    })
    const countAfterThird = ctxSpy.clearRect.mock.calls.length
    expect(countAfterThird).toBeGreaterThan(countAfterSecond)
  })

  it('renders the color-scale legend once geometry is established', () => {
    render(<LiquidityHeatmap />)

    // No legend before any column exists (geomRef is null → empty state).
    expect(screen.queryByLabelText('color scale legend')).not.toBeInTheDocument()

    // First sample establishes geometry (non-zero canvas mocked above): draw()
    // runs in the post-render effect and records geomRef. Because a ref write
    // does not re-render, the legend appears on the NEXT render — the second
    // sample's revision bump — which is the expected ~1s-late UX.
    act(() => {
      vi.advanceTimersByTime(1000)
      useStore.setState({ dom: { bids: [['100010', '1.5']], asks: [['100020', '2']], bid_total: 0, ask_total: 0, ratio: 0 } })
    })
    act(() => {
      vi.advanceTimersByTime(1000)
      useStore.setState({ dom: { bids: [['100010', '1.6']], asks: [['100020', '2.1']], bid_total: 0, ask_total: 0, ratio: 0 } })
    })
    expect(screen.getByLabelText('color scale legend')).toBeInTheDocument()
  })
})

// ── Historical backfill seeding on mount ───────────────────────────────
describe('LiquidityHeatmap — historical seed on mount', () => {
  let originalFetch

  beforeEach(() => {
    __resetDepthHistoryForTest()
    originalFetch = global.fetch
    useStore.setState({
      connected: true,
      price: { last: 100000, mark: 100000, funding_rate: 0, next_funding: 0 },
      dom: emptyDom,
    })
  })

  afterEach(() => {
    global.fetch = originalFetch
    __resetDepthHistoryForTest()
  })

  it('fetches depth-history and seeds the buffer (empty state clears, canvas shows)', async () => {
    const payload = {
      columns: [
        { ts: 1717200000000, mid: 100000, buckets: { '100000.0': { bid: 3, ask: 3 } }, gap: false },
        { ts: 1717200001000, mid: 100050, buckets: { '100000.0': { bid: 1, ask: 4 } }, gap: false },
      ],
      bucket_size: 100,
      window: '2m',
      sample_interval_ms: 1000,
      available: true,
    }
    global.fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => payload })

    render(<LiquidityHeatmap />)

    await waitFor(() => {
      expect(screen.queryByText(/Accumulating liquidity/i)).not.toBeInTheDocument()
    })
    expect(global.fetch).toHaveBeenCalledTimes(1)
    expect(global.fetch.mock.calls[0][0]).toContain('/api/dom/depth-history')
    expect(global.fetch.mock.calls[0][0]).toContain('bucket=100')
  })

  it('does nothing on available:false (empty state persists, no throw)', async () => {
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ columns: [], bucket_size: 100, window: '2m', available: false }),
    })

    render(<LiquidityHeatmap />)

    // Let the fetch promise settle.
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0))
    })
    expect(screen.getByText(/Accumulating liquidity/i)).toBeInTheDocument()
    expect(global.fetch).toHaveBeenCalledTimes(1)
  })

  it('stays silent on fetch error (empty state persists)', async () => {
    global.fetch = vi.fn().mockRejectedValue(new Error('network down'))

    render(<LiquidityHeatmap />)

    await act(async () => {
      await new Promise((r) => setTimeout(r, 0))
    })
    expect(screen.getByText(/Accumulating liquidity/i)).toBeInTheDocument()
  })

  // FIX F1 — an `available:true` response with an EMPTY `columns` array must
  // still mark the bucket as seeded, so a remount does not re-fetch. Before
  // the fix, `seedDepthHistory` was only called when `cols.length > 0`,
  // defeating the guard `seedDepthHistory` itself implements for exactly
  // this case.
  it('marks the bucket seeded on an available:true empty-columns response (no re-fetch on remount)', async () => {
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ columns: [], bucket_size: 100, window: '2m', available: true }),
    })

    const { unmount } = render(<LiquidityHeatmap />)
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0))
    })
    expect(global.fetch).toHaveBeenCalledTimes(1)

    unmount()
    render(<LiquidityHeatmap />)
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0))
    })
    // Remount must NOT trigger a second fetch — the bucket is already
    // marked seeded even though the first response had zero columns.
    expect(global.fetch).toHaveBeenCalledTimes(1)
  })
})

// ── Aggressive-trade overlay: TRADES toggle ────────────────────────────
describe('LiquidityHeatmap — TRADES overlay toggle', () => {
  const LS_TRADES_KEY = 'rtbflow_liquidity_heatmap_trades'

  beforeEach(() => {
    __resetDepthHistoryForTest()
    localStorage.removeItem(LS_TRADES_KEY)
    useStore.setState({
      connected: true,
      price: { last: 100000, mark: 100000, funding_rate: 0, next_funding: 0 },
      dom: emptyDom,
    })
  })

  afterEach(() => {
    localStorage.removeItem(LS_TRADES_KEY)
    __resetDepthHistoryForTest()
  })

  it('renders the TRADES toggle, ON by default when no stored pref', () => {
    render(<LiquidityHeatmap />)
    const btn = screen.getByRole('button', { name: 'TRADES' })
    expect(btn).toBeInTheDocument()
    expect(btn).toHaveAttribute('aria-pressed', 'true')
  })

  it('toggling persists the preference to localStorage', () => {
    render(<LiquidityHeatmap />)
    const btn = screen.getByRole('button', { name: 'TRADES' })

    fireEvent.click(btn)
    expect(localStorage.getItem(LS_TRADES_KEY)).toBe('false')
    expect(btn).toHaveAttribute('aria-pressed', 'false')

    fireEvent.click(btn)
    expect(localStorage.getItem(LS_TRADES_KEY)).toBe('true')
    expect(btn).toHaveAttribute('aria-pressed', 'true')
  })

  it('reads the stored OFF preference on mount', () => {
    localStorage.setItem(LS_TRADES_KEY, 'false')
    render(<LiquidityHeatmap />)
    expect(screen.getByRole('button', { name: 'TRADES' })).toHaveAttribute('aria-pressed', 'false')
  })
})

// ── Aggressive-trade overlay: pure geometry helpers (time-based) ───────
describe('tradeToXY / tradeRadius', () => {
  // Wall-clock window: [windowStart, windowStart+windowMs] = [1000, 3000].
  // plotWidth 300, nominalCellW 20 → margined mapping (FIX 1) reserves
  // nominalCellW/2 (=10) on each side: windowStart→74 (gutter+10, flush to
  // gutter, not bled into it), windowEnd→354 (gutter+plotWidth-10, fully
  // inside the right edge, not clipped).
  const baseCtx = {
    windowStart: 1000,
    windowMs: 2000,
    gutterWidth: 64,
    plotWidth: 300,
    nominalCellW: 20,
    topBucket: 100200,
    bucketSize: 100,
    rowHeight: 10,
    height: 410,
    sampleIntervalMs: 1000,
  }

  it('maps a mid-window trade to a proportional x and interpolated y', () => {
    const xy = tradeToXY({ timestamp: 2000, price: 100000 }, baseCtx)
    // usableW = 300-20 = 280; x = 64 + 10 + ((2000-1000)/2000)*280 = 64+10+140 = 214
    // (midpoint is unaffected by the symmetric margin)
    expect(xy).not.toBeNull()
    expect(xy.x).toBeCloseTo(214)
    // y = (100200 + 50 - 100000)/100 * 10 = 25
    expect(xy.y).toBeCloseTo(25)
  })

  it('maps a trade at windowStart to the margined left edge (flush to gutter, FIX 1)', () => {
    const xy = tradeToXY({ timestamp: 1000, price: 100200 }, baseCtx)
    expect(xy.x).toBeCloseTo(74) // gutterWidth + nominalCellW/2
  })

  it('maps a trade at windowEnd to the margined right edge (fully inside, FIX 1)', () => {
    const xy = tradeToXY({ timestamp: 3000, price: 100200 }, baseCtx)
    expect(xy.x).toBeCloseTo(354) // gutterWidth + plotWidth - nominalCellW/2
  })

  it('returns null when the trade time is beyond the visible window + tolerance', () => {
    // Tolerance is 2x sampleIntervalMs (clock-skew + sampling-lag headroom).
    // windowEnd=3000, tol=2000 → cutoff 5000
    expect(tradeToXY({ timestamp: 5001, price: 100000 }, baseCtx)).toBeNull()
    // windowStart=1000, tol=2000 → cutoff -1000
    expect(tradeToXY({ timestamp: -1001, price: 100000 }, baseCtx)).toBeNull()
  })

  it('clamps a very-recent trade just past windowEnd (within tolerance) to the margined right edge', () => {
    const xy = tradeToXY({ timestamp: 3500, price: 100000 }, baseCtx)
    expect(xy).not.toBeNull()
    expect(xy.x).toBeCloseTo(354) // clamped to windowEnd → margined right edge
  })

  it('returns null when the price is outside the visible price window', () => {
    // Far above → y negative
    expect(tradeToXY({ timestamp: 2000, price: 200000 }, baseCtx)).toBeNull()
    // Far below → y beyond height
    expect(tradeToXY({ timestamp: 2000, price: 50000 }, baseCtx)).toBeNull()
  })

  it('scales radius by size, clamped to [2, 9]', () => {
    expect(tradeRadius(0)).toBe(2)
    expect(tradeRadius(1)).toBeCloseTo(4)   // 2 + sqrt(1)*2
    expect(tradeRadius(100)).toBe(9)         // clamped
    expect(tradeRadius(-5)).toBe(2)          // negative guarded
  })
})

// ── mapTsToX (FIX 1 regression guard) ──────────────────────────────────
// The draw() fillRect calls aren't pixel-tested (jsdom canvas is a stub), so
// this pure-helper assertion is the actual regression guard for FIX 1: the
// newest column's strip must render fully inside the plot (not clipped at
// the right edge) and the oldest column's strip must be flush to the gutter
// (not bleeding into it).
describe('mapTsToX (shared time-axis mapping, FIX 1)', () => {
  const windowStart = 1000
  const windowMs = 2000
  const windowEnd = windowStart + windowMs
  const gutterWidth = 64
  const plotWidth = 300
  const nominalCellW = 20

  it('maps windowEnd to gutterWidth + plotWidth - nominalCellW/2 (newest column fully inside)', () => {
    const x = mapTsToX(windowEnd, windowStart, windowMs, gutterWidth, plotWidth, nominalCellW)
    expect(x).toBeCloseTo(gutterWidth + plotWidth - nominalCellW / 2)
  })

  it('maps windowStart to gutterWidth + nominalCellW/2 (oldest column flush to gutter, no bleed)', () => {
    const x = mapTsToX(windowStart, windowStart, windowMs, gutterWidth, plotWidth, nominalCellW)
    expect(x).toBeCloseTo(gutterWidth + nominalCellW / 2)
  })

  it('clamps usableW to 0 instead of dividing by a negative when plotWidth <= nominalCellW (tiny panel)', () => {
    const tinyPlotWidth = 15 // < nominalCellW (20)
    const xStart = mapTsToX(windowStart, windowStart, windowMs, gutterWidth, tinyPlotWidth, nominalCellW)
    const xEnd = mapTsToX(windowEnd, windowStart, windowMs, gutterWidth, tinyPlotWidth, nominalCellW)
    // usableW clamped to 0 → every ts collapses to the same x, no NaN/negative.
    expect(xStart).toBeCloseTo(gutterWidth + nominalCellW / 2)
    expect(xEnd).toBeCloseTo(gutterWidth + nominalCellW / 2)
  })
})

// ── Hover hit-testing: pure geometry helper (time-based) ───────────────
describe('cellFromXY', () => {
  // Window [1000, 4000], plotWidth 300, cols 3 → nominalCellW 100.
  // Margined mapping (FIX 1): usableW = plotWidth - nominalCellW = 200.
  // Column centers: ts 2000→x180.667, ts 3000→x247.333, ts 4000→x314
  // (ts 4000 = windowEnd, so its strip is fully inside the right edge at
  // gutter+plotWidth-nominalCellW/2 = 314, not clipped at the raw 364).
  const geom = {
    gutterWidth: 64,
    plotWidth: 300,
    rowHeight: 10,
    topBucket: 100200,
    rowCount: 41,
    bucketSize: 100,
    maxQty: 5,
    width: 364,
    height: 410,
    windowStart: 1000,
    windowMs: 3000,
    nominalCellW: 100,
  }
  const columns = [
    { ts: 2000, price: 100000, buckets: new Map([[100000, { bid: 3, ask: 1 }]]) },
    { ts: 3000, price: 100050, buckets: new Map([[100100, { bid: 2, ask: 4 }]]) },
    { ts: 4000, price: 100100, buckets: new Map() },
  ]

  it('maps an in-range (x,y) to the nearest column ts + bucket + bid/ask', () => {
    // mouseX 247.333 → nearest column center is ts 3000 (dx 0) → colIndex 1
    // rowIdx = floor(15/10) = 1 → bucketPrice = 100200 - 100 = 100100
    const cell = cellFromXY(247.3333, 15, geom, columns)
    expect(cell).not.toBeNull()
    expect(cell.colIndex).toBe(1)
    expect(cell.ts).toBe(3000)
    expect(cell.bucketPrice).toBe(100100)
    expect(cell.bid).toBe(2)
    expect(cell.ask).toBe(4)
  })

  it('reports bid/ask 0 when the bucket has no depth at that price', () => {
    // mouseX 314 → nearest is ts 4000 (empty buckets Map) → bucketPrice absent
    const cell = cellFromXY(314, 15, geom, columns)
    expect(cell).not.toBeNull()
    expect(cell.colIndex).toBe(2)
    expect(cell.ts).toBe(4000)
    expect(cell.bucketPrice).toBe(100100)
    expect(cell.bid).toBe(0)
    expect(cell.ask).toBe(0)
  })

  it('returns null in the gutter', () => {
    expect(cellFromXY(30, 15, geom, columns)).toBeNull()
  })

  it('returns null out of horizontal plot bounds', () => {
    // 420 > gutterWidth + plotWidth (364)
    expect(cellFromXY(420, 15, geom, columns)).toBeNull()
  })

  it('returns null out of vertical plot bounds', () => {
    // rowIdx = floor(500/10) = 50 >= rowCount(41)
    expect(cellFromXY(264, 500, geom, columns)).toBeNull()
  })

  it('returns null when geom is unset (before first draw)', () => {
    expect(cellFromXY(264, 15, null, columns)).toBeNull()
  })

  // A cursor inside a time GAP — where the nearest column center is more than
  // half a nominal cell away — must return null instead of snapping to a
  // distant column. Columns here are ts 2000 (x180.667) and 4000 (x314); the
  // missing ts 3000 slot would be at x247.333, which is ~66.7px
  // (> nominalCellW/2 = 50) from either real column.
  it('returns null when the cursor falls in a time gap (no column within half a cell)', () => {
    const gapColumns = [
      { ts: 2000, price: 100000, buckets: new Map([[100000, { bid: 1, ask: 1 }]]) },
      { ts: 4000, price: 100100, buckets: new Map([[100100, { bid: 1, ask: 1 }]]) },
    ]
    expect(cellFromXY(247.3333, 15, geom, gapColumns)).toBeNull()
    // But hovering right over a real column still hits it.
    const hit = cellFromXY(181, 15, geom, gapColumns)
    expect(hit).not.toBeNull()
    expect(hit.ts).toBe(2000)
  })

  it('returns null when the columns array is empty', () => {
    expect(cellFromXY(264, 15, geom, [])).toBeNull()
  })

  // FIX 2 — a column with ts < windowStart (can exist because the count-based
  // tail-slice can span slightly more than windowMs) must never be selected as
  // "nearest", even if its unbounded mapped x would land near the cursor. This
  // keeps the hover-null region exactly matching the painted region (draw()
  // only paints columns with ts in [windowStart, windowEnd]).
  it('returns null when the nearest-by-x column is actually outside [windowStart, windowEnd] (FIX 2)', () => {
    // windowStart=1000. This column's ts is BEFORE the window (unpainted),
    // but its unbounded mapTsToX would land very close to the cursor at the
    // left edge — without the FIX 2 bounds check it would incorrectly win.
    const outOfWindowColumns = [
      { ts: 700, price: 99900, buckets: new Map([[100000, { bid: 9, ask: 9 }]]) },
    ]
    const cursorNearLeftEdge = geom.gutterWidth + geom.nominalCellW / 2 // ≈ where ts=1000 would map
    expect(cellFromXY(cursorNearLeftEdge, 15, geom, outOfWindowColumns)).toBeNull()
  })
})

describe('DomPanel — no LIQUIDITY tab (heatmap promoted to standalone panel)', () => {
  it('no longer exposes a LIQUIDITY tab but keeps its remaining tabs', () => {
    useStore.setState({ connected: true, price: { last: 100000, mark: 100000, funding_rate: 0, next_funding: 0 }, dom: emptyDom })
    localStorage.removeItem('rtbflow_dom_panel_tab')
    render(<DomPanel />)
    expect(screen.queryByText('LIQUIDITY')).toBeNull()
    expect(screen.getByText('PASSIVE LEVELS')).toBeInTheDocument()
    expect(screen.getByText('OB CHANGES')).toBeInTheDocument()
  })

  it('falls back to the default tab when a stale "heatmap" value is persisted', () => {
    useStore.setState({ connected: true, price: { last: 100000, mark: 100000, funding_rate: 0, next_funding: 0 }, dom: emptyDom })
    localStorage.setItem('rtbflow_dom_panel_tab', 'heatmap')
    render(<DomPanel />)
    // Stale 'heatmap' is rejected by the TABS.some(...) guard -> defaults to
    // 'levels' (PASSIVE LEVELS active) without crashing.
    expect(screen.getByText('PASSIVE LEVELS')).toBeInTheDocument()
    expect(screen.queryByText('LIQUIDITY')).toBeNull()
  })
})

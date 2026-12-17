/**
 * Tests for LiquidityHeatmap — jsdom canvas is a stub, so we assert
 * container/empty-state/controls presence rather than pixel output.
 */
import { describe, it, expect, beforeAll, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import LiquidityHeatmap, { tradeToXY, tradeRadius, cellFromXY } from './LiquidityHeatmap'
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
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(400)
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(200)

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

  it('uses the bounded UTC archive without displaying or seeding live samples', async () => {
    const request = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
      const params = new URL(url, 'http://localhost').searchParams
      if (!params.has('provider')) return { ok: true, json: async () => ({ available: false }) }
      const ts = Number(params.get('end'))
      return { ok: true, json: async () => ({
        provider: 'cryptohftdata', fidelity: 'uncertified', available: true, bucket_size: Number(params.get('bucket')),
        columns: [
          { ts: ts - 1000, mid: 80000, buckets: { 80000: { bid: 2, ask: 0 } } },
          { ts, mid: null, buckets: {}, gap: true },
        ],
      }) }
    })
    const fills = []
    ctxSpy.fillRect.mockImplementation(() => fills.push(ctxSpy.fillStyle))
    render(<LiquidityHeatmap />)
    const liveUpdate = () => {
      vi.advanceTimersByTime(1000)
      useStore.setState({ dom: { ...emptyDom, bids: [['100000', '3']] } })
    }
    act(liveUpdate)
    expect(ctxSpy.fillText.mock.calls.some(([label]) => label === '100.000')).toBe(true)
    expect(new URL(request.mock.calls[0][0], 'http://localhost').search).toBe('?window=2m&bucket=100')

    ctxSpy.fillText.mockClear()
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Histórico CryptoHFTData' })))
    expect(screen.getByText('CryptoHFTData · fidelidad no certificada')).toBeVisible()
    expect(screen.queryByRole('group', { name: 'trades' })).not.toBeInTheDocument()
    const picker = screen.getByLabelText('Fin de ventana (UTC)')
    expect(picker).toHaveAttribute('min', '2026-06-17T00:00')
    expect(picker).toHaveAttribute('max', '2026-12-13T23:59:59')
    const beforeInvalid = request.mock.calls.length
    fireEvent.change(picker, { target: { value: '2026-06-16T23:59' } })
    expect(request).toHaveBeenCalledTimes(beforeInvalid)
    fireEvent.change(picker, { target: { value: '2026-12-14T00:00' } })
    expect(request).toHaveBeenCalledTimes(beforeInvalid)
    await act(async () => fireEvent.change(picker, { target: { value: '2026-07-12T10:30' } }))
    const params = new URL(request.mock.lastCall[0], 'http://localhost').searchParams
    expect(Object.fromEntries(params)).toEqual({ provider: 'cryptohftdata', end: String(Date.parse('2026-07-12T10:30Z')), window: '2m', bucket: '100' })
    expect(ctxSpy.fillText.mock.calls.some(([label]) => label === '80.000')).toBe(true)
    expect(fills).toContain('#f59e0b')
    const paints = ctxSpy.clearRect.mock.calls.length
    act(liveUpdate)
    expect(ctxSpy.clearRect).toHaveBeenCalledTimes(paints)

    await act(async () => fireEvent.click(screen.getByRole('button', { name: '$500' })))
    expect(new URL(request.mock.lastCall[0]).searchParams.get('bucket')).toBe('500')
    const beforeReturn = ctxSpy.clearRect.mock.calls.length
    ctxSpy.fillText.mockClear()
    fills.length = 0
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Live' })))
    expect(screen.queryByLabelText('Fin de ventana (UTC)')).not.toBeInTheDocument()
    expect(screen.queryByText('CryptoHFTData · fidelidad no certificada')).not.toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'trades' })).toBeVisible()
    expect(ctxSpy.fillText.mock.calls.some(([label]) => label === '100.000')).toBe(true)
    expect(ctxSpy.fillText.mock.calls.some(([label]) => label === '80.000')).toBe(false)
    expect(fills.filter((fill) => fill.startsWith('rgba(59, 130, 246,'))).toHaveLength(2)
    expect(fills).not.toContain('#f59e0b')
    act(liveUpdate)
    expect(ctxSpy.clearRect.mock.calls.length).toBeGreaterThan(beforeReturn + 1)
  })

  it('shows an explicit archive error rather than live fallback', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => ({
      ok: !url.includes('provider='), json: async () => ({ available: false }),
    }))
    const { container } = render(<LiquidityHeatmap />)
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Histórico CryptoHFTData' })))
    expect(screen.getByRole('alert')).toHaveTextContent('No se pudo cargar el histórico CryptoHFTData')
    expect(container.querySelector('canvas')).toBeNull()
    expect(screen.queryByText('stale')).not.toBeInTheDocument()
  })

  it('caches canvas chrome across data paints and refreshes it on resize while preserving depth colors', () => {
    let resize
    global.ResizeObserver = class {
      constructor(callback) { resize = callback }
      observe() {}
      disconnect() {}
    }
    const computedStyle = vi.spyOn(window, 'getComputedStyle')
    const fills = []
    ctxSpy.fillRect.mockImplementation(() => fills.push(ctxSpy.fillStyle))
    document.documentElement.style.setProperty('--color-panel-alt', '#123456')
    document.documentElement.style.setProperty('--color-text-secondary', '#abcdef')
    try {
      render(<LiquidityHeatmap />)
      act(() => {
        useStore.setState({ dom: { bids: [['100000', '2']], asks: [], bid_total: 0, ask_total: 0, ratio: 0 } })
        vi.advanceTimersByTime(1000)
      })
      expect(fills).toContain('#123456')
      expect(fills.some((fill) => fill.startsWith('rgba(59, 130, 246,'))).toBe(true)
      expect(ctxSpy.fillStyle).toBe('#abcdef')
      const callsAfterMount = computedStyle.mock.calls.length
      document.documentElement.style.setProperty('--color-panel-alt', '#654321')
      act(() => {
        useStore.setState({ dom: { bids: [['100000', '3']], asks: [], bid_total: 0, ask_total: 0, ratio: 0 } })
        vi.advanceTimersByTime(1000)
      })
      expect(computedStyle).toHaveBeenCalledTimes(callsAfterMount)
      expect(fills).not.toContain('#654321')
      act(() => resize())
      expect(fills).toContain('#654321')
    } finally {
      document.documentElement.style.removeProperty('--color-panel-alt')
      document.documentElement.style.removeProperty('--color-text-secondary')
    }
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
    expect(screen.getByLabelText('color scale legend')).toHaveStyle({ background: 'rgba(8, 12, 29, 0.72)' })
    fireEvent.mouseMove(document.querySelector('canvas'), { clientX: 399, clientY: 100 })
    expect(screen.getByRole('tooltip')).toHaveStyle({ background: 'rgba(8, 12, 29, 0.95)' })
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

// ── Aggressive-trade overlay: pure geometry helpers ────────────────────
describe('tradeToXY / tradeRadius', () => {
  const baseCtx = {
    columns: [{ ts: 1000 }, { ts: 2000 }, { ts: 3000 }],
    startColIdx: 0,
    cols: 3,
    gutterWidth: 64,
    colWidth: 100,
    topBucket: 100200,
    bucketSize: 100,
    rowHeight: 10,
    height: 410,
    sampleIntervalMs: 1000,
  }

  it('maps an in-range trade to the nearest column center and interpolated y', () => {
    const xy = tradeToXY({ timestamp: 2000, price: 100000 }, baseCtx)
    // nearest col idx = 1 → xIdx = 3 - (3 - 1) = 1 → x = 64 + 100 + 50 = 214
    expect(xy).not.toBeNull()
    expect(xy.x).toBeCloseTo(214)
    // y = (100200 + 50 - 100000)/100 * 10 = 25
    expect(xy.y).toBeCloseTo(25)
  })

  it('pins the newest trade to the right-edge column', () => {
    const xy = tradeToXY({ timestamp: 3000, price: 100200 }, baseCtx)
    // nearest col idx = 2 → xIdx = 2 → x = 64 + 200 + 50 = 314
    expect(xy.x).toBeCloseTo(314)
  })

  it('returns null when the trade time is beyond the visible window + tolerance', () => {
    // Tolerance is 2x sampleIntervalMs (clock-skew + sampling-lag headroom).
    // lastTs=3000, tol=2000 → cutoff 5000
    expect(tradeToXY({ timestamp: 5001, price: 100000 }, baseCtx)).toBeNull()
    // firstTs=1000, tol=2000 → cutoff -1000
    expect(tradeToXY({ timestamp: -1001, price: 100000 }, baseCtx)).toBeNull()
  })

  it('accepts a very-recent trade just past the last column within tolerance', () => {
    const xy = tradeToXY({ timestamp: 3500, price: 100000 }, baseCtx)
    expect(xy).not.toBeNull()
    expect(xy.x).toBeCloseTo(314) // still the right-edge column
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

// ── Hover hit-testing: pure geometry helper ────────────────────────────
describe('cellFromXY', () => {
  const geom = {
    gutterWidth: 64,
    colWidth: 100,
    rowHeight: 10,
    topBucket: 100200,
    rowCount: 41,
    startColIdx: 0,
    cols: 3,
    bucketSize: 100,
    maxQty: 5,
    width: 364,
    height: 410,
    columnsLen: 3,
  }
  const columns = [
    { ts: 1000, price: 100000, buckets: new Map([[100000, { bid: 3, ask: 1 }]]) },
    { ts: 2000, price: 100050, buckets: new Map([[100100, { bid: 2, ask: 4 }]]) },
    { ts: 3000, price: 100100, buckets: new Map() },
  ]

  it('maps an in-range (x,y) to the correct column ts + bucket + bid/ask', () => {
    // xIdx = floor((200-64)/100) = 1 → i = 3-3+1 = 1 (ts 2000)
    // rowIdx = floor(15/10) = 1 → bucketPrice = 100200 - 100 = 100100
    const cell = cellFromXY(200, 15, geom, columns)
    expect(cell).not.toBeNull()
    expect(cell.colIndex).toBe(1)
    expect(cell.ts).toBe(2000)
    expect(cell.bucketPrice).toBe(100100)
    expect(cell.bid).toBe(2)
    expect(cell.ask).toBe(4)
  })

  it('reports bid/ask 0 when the bucket has no depth at that price', () => {
    // i = 2 (empty buckets Map), same row → bucketPrice 100100 absent
    const cell = cellFromXY(300, 15, geom, columns)
    expect(cell).not.toBeNull()
    expect(cell.colIndex).toBe(2)
    expect(cell.ts).toBe(3000)
    expect(cell.bucketPrice).toBe(100100)
    expect(cell.bid).toBe(0)
    expect(cell.ask).toBe(0)
  })

  it('returns null in the gutter', () => {
    expect(cellFromXY(30, 15, geom, columns)).toBeNull()
  })

  it('returns null out of horizontal plot bounds', () => {
    // xIdx = floor((400-64)/100) = 3 >= cols(3)
    expect(cellFromXY(400, 15, geom, columns)).toBeNull()
  })

  it('returns null out of vertical plot bounds', () => {
    // rowIdx = floor(500/10) = 50 >= rowCount(41)
    expect(cellFromXY(200, 500, geom, columns)).toBeNull()
  })

  it('returns null when geom is unset (before first draw)', () => {
    expect(cellFromXY(200, 15, null, columns)).toBeNull()
  })

  // FIX T1 — defensive guard against a stale-geom hover race: `i` is derived
  // from the geom SNAPSHOT's `columnsLen`, then used to index the LIVE
  // `columns` array. If the live array shrank (or the ref hasn't caught up)
  // since the snapshot was recorded, `i` can point past the live array's end
  // even though it passes the geom-based `[startColIdx, columnsLen-1]` check.
  it('returns null when the live columns array is shorter than the geom snapshot (T1 guard)', () => {
    // geom says columnsLen=3, so xIdx=2 → i=2, which passes the geom check
    // (0 <= 2 <= 2). But the LIVE columns array here only has 2 entries
    // (index 2 is out of range) — the T1 guard must catch this and null out.
    const shrunkColumns = columns.slice(0, 2)
    expect(cellFromXY(300, 15, geom, shrunkColumns)).toBeNull()
  })

  it('returns null when i would fall before startColIdx (buffer below window)', () => {
    // columnsLen 1 < cols 3, so leftmost cells map to negative indices
    const partial = { ...geom, columnsLen: 1, startColIdx: 0 }
    const cols1 = [{ ts: 9000, price: 100000, buckets: new Map([[100100, { bid: 7, ask: 0 }]]) }]
    // xIdx=0 → i = 1-3+0 = -2 → below startColIdx → null
    expect(cellFromXY(100, 15, partial, cols1)).toBeNull()
    // xIdx=2 → i = 1-3+2 = 0 → valid, ts 9000
    const hit = cellFromXY(300, 15, partial, cols1)
    expect(hit).not.toBeNull()
    expect(hit.ts).toBe(9000)
    expect(hit.bid).toBe(7)
  })
})

describe('DomPanel — LIQUIDITY tab', () => {
  it('exposes the LIQUIDITY tab and renders the heatmap when selected', () => {
    useStore.setState({ connected: true, price: { last: 100000, mark: 100000, funding_rate: 0, next_funding: 0 }, dom: emptyDom })
    localStorage.removeItem('rtbflow_dom_panel_tab')
    render(<DomPanel />)
    const tabButton = screen.getByText('LIQUIDITY')
    expect(tabButton).toBeInTheDocument()
    fireEvent.click(tabButton)
    expect(screen.getByText(/Accumulating liquidity/i)).toBeInTheDocument()
  })
})

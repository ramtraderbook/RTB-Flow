import { useCallback, useEffect, useRef, useState } from 'react'
import useStore from '../hooks/useStore'
import useDepthHistory, { columnFromApiRow, isDepthHistorySeeded, seedDepthHistory } from '../hooks/useDepthHistory'
import type { Column } from '../hooks/useDepthHistory'
import useHistoricalDepth, { historicalEndMs, HISTORICAL_MIN, HISTORICAL_MAX } from '../hooks/useHistoricalDepth'
import { formatPriceLevel, formatQty, formatTimeMs } from '../utils/format'

const DEPTH_HISTORY_API = '/api/dom/depth-history'

// ── Visual constants ────────────────────────────────────────────────────
const TEXT_DIM = 'var(--color-text-secondary)'
const BORDER = 'var(--color-border)'
const BID_COLOR = '#3b82f6'  // --color-dom-bid
const ASK_COLOR = '#f43f5e'  // --color-dom-ask
const PRICE_COLOR = '#f59e0b' // --color-dom-price
const GAP_MARKER_COLOR = '#f59e0b' // amber — reconstructed-book sequence gap
const TRADE_BUY_COLOR = '#22c55e'  // --color-dom-buy
const TRADE_SELL_COLOR = '#ef4444' // --color-dom-sell
const TRADE_BUY_STROKE = '#166534' // darker green — dot contrast
const TRADE_SELL_STROKE = '#991b1b' // darker red — dot contrast

// ── Persisted controls ───────────────────────────────────────────────────
const WINDOWS: { key: string; label: string; cols: number }[] = [
  { key: '2m', label: '2m', cols: 120 },
  { key: '5m', label: '5m', cols: 300 },
  { key: '10m', label: '10m', cols: 600 },
  { key: '20m', label: '20m', cols: 1200 },
]
// Both multiples of the backend's $100 source grid (DOM_GROUP_SIZE) so every
// bucket aggregates a uniform number of source groups (1 and 5 respectively).
// A non-multiple (e.g. $250) aliases into a false bright/dim sawtooth stripe
// pattern because alternating buckets would span 2 vs 3 source groups.
const BUCKETS = [100, 500]
const SCALES = ['log', 'linear'] as const

// Shared sample interval — both the history hook's polling cadence AND the
// trade-overlay time-matching tolerance derive from this single source, so
// they never drift apart (was duplicated as two separate literal `1000`s).
const SAMPLE_INTERVAL_MS = 1000

const LS_WINDOW_KEY = 'rtbflow_liquidity_heatmap_window'
const LS_BUCKET_KEY = 'rtbflow_liquidity_heatmap_bucket'
const LS_SCALE_KEY = 'rtbflow_liquidity_heatmap_scale'
const LS_TRADES_KEY = 'rtbflow_liquidity_heatmap_trades'

// Number of price buckets visible above/below current price row (visible window).
const VISIBLE_ROWS_HALF = 20

function clamp01(v: number) {
  if (v < 0) return 0
  if (v > 1) return 1
  return v
}

// ── Aggressive-trade overlay geometry (pure, unit-tested) ─────────────────
// Maps a single aggressive trade to canvas coordinates, reusing the EXACT
// column-index → x and price → y math the heatmap's draw() uses for cells and
// the price line. Returns null when the trade falls outside the visible time
// window (± one sample interval of tolerance) or the visible price window —
// callers skip those trades. Kept pure so the alignment math is testable
// outside the canvas closure.
export interface TradeXYContext {
  columns: { ts: number }[]
  startColIdx: number
  cols: number          // activeWindow.cols
  gutterWidth: number
  colWidth: number
  topBucket: number
  bucketSize: number
  rowHeight: number
  height: number
  sampleIntervalMs: number
}

export function tradeToXY(
  trade: { timestamp: number; price: number },
  ctx: TradeXYContext,
): { x: number; y: number } | null {
  const {
    columns, startColIdx, cols, gutterWidth, colWidth,
    topBucket, bucketSize, rowHeight, height, sampleIntervalMs,
  } = ctx
  const lastIdx = columns.length - 1
  if (lastIdx < startColIdx) return null

  const firstTs = columns[startColIdx].ts
  const lastTs = columns[lastIdx].ts
  // Extend the accepted window by 2x the sample interval: trade timestamps
  // are Binance SERVER time while live column ts are the client's
  // `Date.now()`, so the tolerance must absorb clock skew on top of the
  // ~1s sampling lag — not just the lag alone. Nearest-column pinning
  // (below) already prevents phantom columns from a wider tolerance; 2x
  // only avoids silently dropping a just-arrived right-edge trade.
  const tol = 2 * sampleIntervalMs
  if (trade.timestamp < firstTs - tol || trade.timestamp > lastTs + tol) return null

  // Nearest visible column by ts. Columns are ascending in ts, so once we pass
  // the trade timestamp the distance only grows — we can stop early.
  let bestIdx = startColIdx
  let bestDelta = Math.abs(columns[startColIdx].ts - trade.timestamp)
  for (let i = startColIdx + 1; i <= lastIdx; i++) {
    const d = Math.abs(columns[i].ts - trade.timestamp)
    if (d < bestDelta) {
      bestDelta = d
      bestIdx = i
    }
    if (columns[i].ts > trade.timestamp) break
  }

  const xIdx = cols - (columns.length - bestIdx)
  const x = gutterWidth + xIdx * colWidth + colWidth / 2

  // Same interpolation as the price line: continuous within the bucket row.
  const y = (topBucket + bucketSize / 2 - trade.price) / bucketSize * rowHeight
  if (y < 0 || y > height) return null

  return { x, y }
}

// Radius scaled by trade size: ~1 BTC → a small ~4px dot, whales clearly
// larger, capped so dots never swamp the cells beneath them.
export function tradeRadius(quantity: number): number {
  const q = quantity > 0 ? quantity : 0
  return Math.max(2, Math.min(9, 2 + Math.sqrt(q) * 2))
}

function normalize(qty: number, maxQty: number, scale: 'log' | 'linear') {
  if (maxQty <= 0 || qty <= 0) return 0
  if (scale === 'linear') return clamp01(qty / maxQty)
  return clamp01(Math.log1p(qty) / Math.log1p(maxQty))
}

// ── Hover hit-testing geometry (pure, unit-tested) ────────────────────────
// Snapshot of the draw() geometry recorded at the END of each paint. Hover
// hit-testing reads this WITHOUT touching the canvas — the tooltip/crosshair
// are HTML overlays, so hover never triggers a redraw.
export interface HeatmapGeom {
  gutterWidth: number
  colWidth: number
  rowHeight: number
  topBucket: number
  rowCount: number
  startColIdx: number
  cols: number        // activeWindow.cols
  bucketSize: number
  maxQty: number
  width: number
  height: number
  columnsLen: number
}

export interface HeatmapCell {
  colIndex: number
  ts: number
  bucketPrice: number
  bid: number
  ask: number
}

// Inverse of the cell forward mapping used by draw():
//   forward: xIdx = cols - (columnsLen - i)  → x = gutterWidth + xIdx*colWidth
//            rowIdx = round((topBucket - bucketPrice)/bucketSize) → y = rowIdx*rowHeight
// Since bucketPrice and topBucket are both exact multiples of bucketSize, that
// round is a no-op integer, so the inverse names the SAME bucket the fill drew.
// Returns null in the gutter, out of plot bounds, or when geom is unset.
export function cellFromXY(
  mouseX: number,
  mouseY: number,
  geom: HeatmapGeom | null,
  columns: Column[],
): HeatmapCell | null {
  if (!geom) return null
  const { gutterWidth, colWidth, rowHeight, topBucket, rowCount, startColIdx, cols, bucketSize, columnsLen } = geom
  if (mouseX < gutterWidth) return null
  if (colWidth <= 0 || rowHeight <= 0) return null

  const xIdx = Math.floor((mouseX - gutterWidth) / colWidth)
  if (xIdx < 0 || xIdx >= cols) return null

  const i = columnsLen - cols + xIdx
  if (i < startColIdx || i > columnsLen - 1) return null
  // FIX T1 — defensive guard against a stale-geom hover race: `i` is derived
  // from the geom SNAPSHOT's `columnsLen` (recorded at the end of the last
  // draw()), but indexes the LIVE `columns` array, which can have shifted
  // between that paint and this mousemove. If the live array is shorter than
  // what the snapshot assumed, bail out to "no tooltip" instead of reading a
  // neighbor cell.
  if (i < 0 || i >= columns.length) return null

  const rowIdx = Math.floor(mouseY / rowHeight)
  if (rowIdx < 0 || rowIdx >= rowCount) return null

  const bucketPrice = topBucket - rowIdx * bucketSize
  const col = columns[i]
  if (!col || !Number.isFinite(col.price)) return null
  const depth = col.buckets.get(bucketPrice)
  return {
    colIndex: i,
    ts: col.ts,
    bucketPrice,
    bid: depth ? depth.bid : 0,
    ask: depth ? depth.ask : 0,
  }
}

export default function LiquidityHeatmap() {
  const [historical, setHistorical] = useState(false)
  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
      <div role="group" aria-label="Fuente de liquidez" className="border-b border-border bg-panel-alt"
        style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '6px', padding: '4px 8px' }}>
        {[{ archive: false, label: 'Live' }, { archive: true, label: 'Histórico CryptoHFTData' }].map(({ archive, label }) => (
          <button key={label} type="button" aria-pressed={historical === archive} onClick={() => setHistorical(archive)}
            style={{
              background: historical === archive ? 'var(--color-primary-wash)' : 'transparent',
              color: historical === archive ? 'var(--color-focus-ring)' : TEXT_DIM,
              border: `1px solid ${historical === archive ? 'var(--color-primary)' : BORDER}`,
              borderRadius: '3px', padding: '1px 5px', fontSize: '10px', cursor: 'pointer',
            }}>
            {label}
          </button>
        ))}
        {historical && <span style={{ color: PRICE_COLOR, fontSize: '10px', fontWeight: 600 }}>
          CryptoHFTData · fidelidad no certificada
        </span>}
      </div>
      <HeatmapView key={historical ? 'archive' : 'live'} historical={historical} />
    </div>
  )
}

function HeatmapView({ historical }: { historical: boolean }) {
  const [endInput, setEndInput] = useState(HISTORICAL_MAX)
  const [windowKey, setWindowKey] = useState(() => {
    const stored = localStorage.getItem(LS_WINDOW_KEY)
    return WINDOWS.some((w) => w.key === stored) ? (stored as string) : '2m'
  })
  const [bucketSize, setBucketSize] = useState(() => {
    const stored = parseInt(localStorage.getItem(LS_BUCKET_KEY) || '', 10)
    return BUCKETS.includes(stored) ? stored : 100
  })
  const [scale, setScale] = useState<'log' | 'linear'>(() => {
    const stored = localStorage.getItem(LS_SCALE_KEY)
    return (SCALES as readonly string[]).includes(stored || '') ? (stored as 'log' | 'linear') : 'log'
  })
  const [showTrades, setShowTrades] = useState(() => {
    const stored = localStorage.getItem(LS_TRADES_KEY)
    if (stored === 'true') return true
    if (stored === 'false') return false
    return true // default ON
  })

  const activeWindow = WINDOWS.find((w) => w.key === windowKey) || WINDOWS[0]

  const live = useDepthHistory({
    enabled: !historical,
    maxCols: activeWindow.cols,
    bucketSize,
    sampleIntervalMs: SAMPLE_INTERVAL_MS,
  })
  const endMs = historical ? historicalEndMs(endInput) : null
  const archive = useHistoricalDepth(windowKey, bucketSize, endMs)
  const { connected, revision } = live
  const columns = historical ? archive.columns : live.columns
  const showLiveTrades = !historical && showTrades

  const canvasRef = useRef<HTMLCanvasElement>(null)
  const containerRef = useRef<HTMLDivElement>(null)
  const chromeRef = useRef({ background: '#080C1D', textDim: '#B9C0DE' })

  // Draw geometry snapshot for hover hit-testing (recorded at end of draw()).
  // A ref — NOT state — so recording it never triggers a re-render/redraw.
  const geomRef = useRef<HeatmapGeom | null>(null)

  // Hover overlay state. CRITICAL: this is intentionally NOT in the `draw`
  // useCallback deps NOR the redraw effect deps — the crosshair + tooltip are
  // pure HTML overlays, so moving the mouse must never repaint the canvas
  // (that would be a redraw storm and could reintroduce the freeze class).
  const [hoverInfo, setHoverInfo] = useState<{ x: number; y: number; cell: HeatmapCell } | null>(null)

  // ── Historical backfill seed ──────────────────────────────────────────
  // On mount and on every bucket change, best-effort fetch the reconstructed
  // historical depth grid and SEED the ring buffer so the heatmap shows
  // history immediately instead of cold-starting empty. The module singleton
  // de-dupes seeds per bucket size, so this fetch only needs to fire once per
  // bucket; we read the current window through a ref to avoid re-fetching on
  // window changes (which the seed guard would discard anyway).
  const windowKeyRef = useRef(windowKey)
  useEffect(() => {
    windowKeyRef.current = windowKey
  }, [windowKey])

  useEffect(() => {
    // Already seeded for this bucket size (even by an empty-columns
    // response) — skip the redundant network fetch on remount.
    if (historical || isDepthHistorySeeded(bucketSize)) return

    const ctrl = new AbortController()
    let cancelled = false
    const w = windowKeyRef.current

    fetch(`${DEPTH_HISTORY_API}?window=${w}&bucket=${bucketSize}`, { signal: ctrl.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((json) => {
        if (cancelled || !json || json.available !== true) return
        // Defensive: ignore a payload bucketed differently than requested.
        if (typeof json.bucket_size === 'number' && json.bucket_size !== bucketSize) return
        const rows: unknown[] = Array.isArray(json.columns) ? json.columns : []
        const cols = rows
          .map((r) => columnFromApiRow(r as never))
          .filter((c): c is Column => c !== null)
        // Always seed (even with an empty `cols` array) — `seedDepthHistory`
        // marks the bucket as seeded regardless of column count so a remount
        // does not re-fetch an available-but-empty response every time.
        seedDepthHistory(bucketSize, cols)
      })
      .catch(() => {
        // Silent — history is best-effort augmentation; live path continues.
      })

    return () => {
      cancelled = true
      ctrl.abort()
    }
    // Seed once per bucket size; window is read via ref (see above).

  }, [bucketSize, historical])

  const handleWindow = (k: string) => {
    if (k === windowKey) return
    setWindowKey(k)
    if (historical) setHoverInfo(null)
    else localStorage.setItem(LS_WINDOW_KEY, k)
  }
  const handleBucket = (b: number) => {
    if (b === bucketSize) return
    setBucketSize(b)
    if (historical) setHoverInfo(null)
    else localStorage.setItem(LS_BUCKET_KEY, String(b))
  }
  const handleScale = (s: 'log' | 'linear') => {
    if (s === scale) return
    setScale(s)
    if (!historical) localStorage.setItem(LS_SCALE_KEY, s)
  }
  const handleTrades = () => {
    setShowTrades((prev) => {
      const next = !prev
      localStorage.setItem(LS_TRADES_KEY, String(next))
      return next
    })
  }

  // ── Canvas drawing ────────────────────────────────────────────────────
  // `draw` reads current data via closure; it is NOT re-created on every
  // ResizeObserver tick, only when the underlying data/config actually
  // changes. The ResizeObserver itself is set up once (mount-scoped) and
  // always invokes the latest `draw` via a ref, so resizing the container
  // never tears down/recreates the observer or reallocates the canvas
  // backing store unless the pixel dimensions actually changed.
  const draw = useCallback(() => {
    // Revision is a redraw signal for the mutable singleton history buffer.
    void revision
    const canvas = canvasRef.current
    const container = containerRef.current
    if (!canvas || !container) return
    if (columns.length === 0) {
      geomRef.current = null
      return
    }

    const dpr = window.devicePixelRatio || 1
    const width = container.clientWidth
    const height = container.clientHeight
    if (width === 0 || height === 0) {
      geomRef.current = null
      return
    }

    // Compare against the canvas element's OWN backing-store size (not a
    // component-level ref) so a freshly remounted canvas — which always
    // starts at the browser default 300x150 — is detected as needing a
    // reallocation. A ref-based gate would keep stale dimensions across a
    // remount (e.g. bucket-size change unmounts/remounts the canvas via the
    // `hasData` conditional) and never resize the new element.
    const pixelWidth = Math.floor(width * dpr)
    const pixelHeight = Math.floor(height * dpr)
    if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
      canvas.width = pixelWidth
      canvas.height = pixelHeight
      canvas.style.width = `${width}px`
      canvas.style.height = `${height}px`
    }

    const ctx = canvas.getContext('2d')
    if (!ctx) return
    const { background, textDim } = chromeRef.current
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.clearRect(0, 0, width, height)
    ctx.fillStyle = background
    ctx.fillRect(0, 0, width, height)

    // A masked archive tail has no price. Center on the last known book;
    // draw only gap ticks if the whole window lacks a valid reference.
    let lastPriced = columns.length - 1
    while (lastPriced >= 0 && !Number.isFinite(columns[lastPriced].price)) lastPriced--
    const currentPrice = columns[lastPriced]?.price ?? NaN
    const currentBucket = Math.floor(currentPrice / bucketSize) * bucketSize

    const rowCount = VISIBLE_ROWS_HALF * 2 + 1
    const topBucket = currentBucket + VISIBLE_ROWS_HALF * bucketSize
    const gutterWidth = 64
    const plotWidth = width - gutterWidth
    if (plotWidth <= 0) {
      geomRef.current = null
      return
    }
    const colWidth = plotWidth / activeWindow.cols
    const rowHeight = height / rowCount

    // Draw cells — newest column on the right, so offset from the end.
    const startColIdx = Math.max(0, columns.length - activeWindow.cols)

    // maxQty for normalization (across visible columns only)
    let maxQty = 0
    for (let i = startColIdx; i < columns.length; i++) {
      for (const depth of columns[i].buckets.values()) {
        if (depth.bid > maxQty) maxQty = depth.bid
        if (depth.ask > maxQty) maxQty = depth.ask
      }
    }

    for (let i = startColIdx; i < columns.length; i++) {
      const col = columns[i]
      const xIdx = activeWindow.cols - (columns.length - i)
      const x = gutterWidth + xIdx * colWidth

      for (const [bucketPrice, depth] of col.buckets) {
        const rowIdx = Math.round((topBucket - bucketPrice) / bucketSize)
        if (rowIdx < 0 || rowIdx >= rowCount) continue
        const y = rowIdx * rowHeight

        // Draw ask first, then bid on top half of the cell if both present,
        // keeping it simple: split the cell vertically when both sides exist.
        const hasBid = depth.bid > 0
        const hasAsk = depth.ask > 0

        if (hasAsk) {
          const alpha = normalize(depth.ask, maxQty, scale)
          ctx.fillStyle = hexToRgba(ASK_COLOR, alpha)
          ctx.fillRect(x, y, colWidth + 0.5, hasBid ? rowHeight / 2 : rowHeight)
        }
        if (hasBid) {
          const alpha = normalize(depth.bid, maxQty, scale)
          ctx.fillStyle = hexToRgba(BID_COLOR, alpha)
          const by = hasAsk ? y + rowHeight / 2 : y
          ctx.fillRect(x, by, colWidth + 0.5, hasAsk ? rowHeight / 2 : rowHeight)
        }
      }

      // Unreliability marker: a subtle 2px amber tick at the top of any
      // column whose reconstructed book had a sequence gap (see backend
      // `gap` field). Purely additive — does not touch cell/price-line math.
      if (col.gap) {
        ctx.fillStyle = GAP_MARKER_COLOR
        ctx.fillRect(x, 0, colWidth + 0.5, 2)
      }
    }

    if (!Number.isFinite(currentPrice)) {
      geomRef.current = null
      return
    }

    // Current price line — interpolated within the current bucket row
    // instead of quantized to the row center, so it tracks the live price
    // continuously (up to ±bucketSize/2 of visual error otherwise).
    const priceRowContinuous = (topBucket + bucketSize / 2 - currentPrice) / bucketSize
    const priceY = priceRowContinuous * rowHeight
    ctx.strokeStyle = PRICE_COLOR
    ctx.lineWidth = 1
    ctx.beginPath()
    ctx.moveTo(gutterWidth, priceY)
    ctx.lineTo(width, priceY)
    ctx.stroke()

    // Price axis labels — a handful, evenly spaced
    ctx.fillStyle = textDim
    ctx.font = '9px monospace'
    ctx.textAlign = 'right'
    ctx.textBaseline = 'middle'
    const labelStep = Math.max(1, Math.round(rowCount / 8))
    for (let r = 0; r < rowCount; r += labelStep) {
      const bucketPrice = topBucket - r * bucketSize
      const y = r * rowHeight + rowHeight / 2
      ctx.fillText(formatPriceLevel(bucketPrice), gutterWidth - 6, y)
    }

    // ── Aggressive-trade overlay ──────────────────────────────────────────
    // Drawn LAST so dots sit on top of cells / price line / gap ticks / axis
    // labels. Trades are read at draw time via getState() rather than a store
    // subscription: subscribing to `aggressiveOrders` would trigger ~10
    // redraws/sec (the 100ms flush). The overlay instead refreshes on the
    // existing ~1s revision-driven redraw — acceptable latency for a
    // monitoring view. So `aggressiveOrders` is intentionally NOT in the deps.
    if (showLiveTrades && columns.length > 0) {
      const trades = useStore.getState().aggressiveOrders
      const xyCtx: TradeXYContext = {
        columns,
        startColIdx,
        cols: activeWindow.cols,
        gutterWidth,
        colWidth,
        topBucket,
        bucketSize,
        rowHeight,
        height,
        sampleIntervalMs: SAMPLE_INTERVAL_MS,
      }
      ctx.lineWidth = 0.5
      // `aggressiveOrders` is newest-first. Iterate NEWEST-last (reverse
      // index, non-mutating — no `.reverse()` on the store's array) so that
      // when two trades land on/near the same pixel, the NEWEST dot paints
      // on top of older ones instead of being occluded by them.
      for (let i = trades.length - 1; i >= 0; i--) {
        const t = trades[i]
        if (!t || typeof t.price !== 'number' || typeof t.timestamp !== 'number') continue
        const xy = tradeToXY(t, xyCtx)
        if (!xy) continue
        const isBuy = t.side === 'BUY'
        const r = tradeRadius(t.quantity)
        ctx.fillStyle = hexToRgba(isBuy ? TRADE_BUY_COLOR : TRADE_SELL_COLOR, 0.75)
        ctx.beginPath()
        ctx.arc(xy.x, xy.y, r, 0, Math.PI * 2)
        ctx.fill()
        ctx.strokeStyle = hexToRgba(isBuy ? TRADE_BUY_STROKE : TRADE_SELL_STROKE, 0.9)
        ctx.stroke()
      }
    }
    // Record the final geometry snapshot for hover hit-testing. Pure data
    // capture — no canvas mutation — read later by `cellFromXY` on mousemove
    // so hover never repaints the canvas.
    geomRef.current = {
      gutterWidth,
      colWidth,
      rowHeight,
      topBucket,
      rowCount,
      startColIdx,
      cols: activeWindow.cols,
      bucketSize,
      maxQty,
      width,
      height,
      columnsLen: columns.length,
    }
    // `revision` is included so this callback identity — and therefore the
    // redraw effect below — changes on every sample, even though the
    // `columns` array reference from useDepthHistory can stay stable while
    // the buffer is below its window size (module singleton mutates in
    // place). Do not rely on `columns` identity alone to detect new data.
  }, [columns, revision, bucketSize, scale, showLiveTrades, activeWindow.cols])

  const drawRef = useRef(draw)
  useEffect(() => {
    drawRef.current = draw
  }, [draw])

  // Mount-scoped: create the ResizeObserver once and keep it for the
  // component's lifetime — it always calls the latest `draw` via the ref.
  useEffect(() => {
    const container = containerRef.current
    if (!container) return

    const refreshChrome = () => {
      const chrome = getComputedStyle(document.documentElement)
      chromeRef.current = {
        background: chrome.getPropertyValue('--color-panel-alt').trim() || '#080C1D',
        textDim: chrome.getPropertyValue('--color-text-secondary').trim() || '#B9C0DE',
      }
    }
    refreshChrome()
    const resizeObserver = new ResizeObserver(() => {
      refreshChrome()
      drawRef.current()
    })
    resizeObserver.observe(container)

    return () => resizeObserver.disconnect()

  }, [])

  // Redraw when the data/config actually changes (roughly once per sample).
  // `revision` (not `columns` identity) is the reliable "new data" signal —
  // see the comment on `draw`'s deps above.
  useEffect(() => {
    draw()
  }, [columns, revision, bucketSize, scale, showLiveTrades, connected, activeWindow.cols, draw])

  // ── Hover hit-testing (HTML overlays only — no canvas repaint) ─────────
  const handleMouseMove = useCallback(
    (e: React.MouseEvent<HTMLCanvasElement>) => {
      const canvas = canvasRef.current
      if (!canvas) return
      const rect = canvas.getBoundingClientRect()
      const mx = e.clientX - rect.left
      const my = e.clientY - rect.top
      const cell = cellFromXY(mx, my, geomRef.current, columns)
      // Only surface the overlay when the cursor is over a real plot cell;
      // otherwise clear it (gutter, out of bounds, or before first draw).
      setHoverInfo(cell ? { x: mx, y: my, cell } : null)
    },
    [columns],
  )
  const handleMouseLeave = useCallback(() => setHoverInfo(null), [])

  const hasData = columns.length > 0
  const geom = geomRef.current
  const emptyMessage = !historical ? 'Accumulating liquidity…'
    : endMs === null ? 'Elegí una fecha y hora UTC dentro del rango disponible.'
    : archive.pending ? 'Cargando histórico CryptoHFTData…'
    : archive.error ? 'No se pudo cargar el histórico CryptoHFTData.'
    : 'Sin datos para esta ventana UTC.'

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, opacity: connected ? 1 : 0.5, transition: 'opacity 0.3s ease' }}>
      {/* Controls bar */}
      <div className="border-b border-border bg-panel-alt" style={{
        padding: '4px 8px',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'flex-end',
        gap: '8px',
        flexShrink: 0,
        flexWrap: 'wrap',
      }}>
        {historical && (
          <label style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '4px', fontSize: '10px', color: TEXT_DIM }}>
            Fin de ventana (UTC)
            <input type="datetime-local" min={HISTORICAL_MIN} max={HISTORICAL_MAX} step={1}
              value={endInput} aria-invalid={endMs === null}
              className="border border-border bg-panel-alt"
              style={{ color: 'inherit', colorScheme: 'dark', fontFamily: 'monospace' }}
              onChange={(e) => { setEndInput(e.currentTarget.value); setHoverInfo(null) }} />
          </label>
        )}
        {!connected && (
          <span style={{ color: PRICE_COLOR, fontSize: '9px', fontWeight: 600, marginRight: 'auto' }}>
            stale
          </span>
        )}

        {/* Window */}
        <div role="group" aria-label="window" style={{ display: 'flex', gap: '2px' }}>
          {WINDOWS.map((w) => (
            <button
              key={w.key}
              onClick={() => handleWindow(w.key)}
              title={`Window ${w.label}`}
              style={{
                background: w.key === windowKey ? 'var(--color-primary-wash)' : 'transparent',
                color: w.key === windowKey ? 'var(--color-focus-ring)' : TEXT_DIM,
                border: `1px solid ${w.key === windowKey ? 'var(--color-primary)' : BORDER}`,
                borderRadius: '3px',
                padding: '1px 5px',
                fontSize: '9px',
                fontWeight: w.key === windowKey ? 700 : 400,
                cursor: 'pointer',
                lineHeight: '1.5',
              }}
            >
              {w.label}
            </button>
          ))}
        </div>

        {/* Bucket */}
        <div role="group" aria-label="bucket" style={{ display: 'flex', gap: '2px' }}>
          {BUCKETS.map((b) => (
            <button
              key={b}
              onClick={() => handleBucket(b)}
              title={`Bucket $${b}`}
              style={{
                background: b === bucketSize ? 'var(--color-primary-wash)' : 'transparent',
                color: b === bucketSize ? 'var(--color-focus-ring)' : TEXT_DIM,
                border: `1px solid ${b === bucketSize ? 'var(--color-primary)' : BORDER}`,
                borderRadius: '3px',
                padding: '1px 5px',
                fontSize: '9px',
                fontWeight: b === bucketSize ? 700 : 400,
                cursor: 'pointer',
                lineHeight: '1.5',
              }}
            >
              ${b}
            </button>
          ))}
        </div>

        {/* Scale */}
        <div role="group" aria-label="scale" style={{ display: 'flex', gap: '2px' }}>
          {SCALES.map((s) => (
            <button
              key={s}
              onClick={() => handleScale(s)}
              title={`Color scale ${s}`}
              style={{
                background: s === scale ? 'var(--color-primary-wash)' : 'transparent',
                color: s === scale ? 'var(--color-focus-ring)' : TEXT_DIM,
                border: `1px solid ${s === scale ? 'var(--color-primary)' : BORDER}`,
                borderRadius: '3px',
                padding: '1px 5px',
                fontSize: '9px',
                fontWeight: s === scale ? 700 : 400,
                cursor: 'pointer',
                lineHeight: '1.5',
                textTransform: 'uppercase',
              }}
            >
              {s}
            </button>
          ))}
        </div>

        {/* Trades overlay toggle */}
        {!historical && <div role="group" aria-label="trades" style={{ display: 'flex', gap: '2px' }}>
          <button
            onClick={handleTrades}
            title="Toggle aggressive-trade overlay"
            aria-pressed={showTrades}
            style={{
              background: showTrades ? 'var(--color-primary-wash)' : 'transparent',
              color: showTrades ? 'var(--color-focus-ring)' : TEXT_DIM,
              border: `1px solid ${showTrades ? 'var(--color-primary)' : BORDER}`,
              borderRadius: '3px',
              padding: '1px 5px',
              fontSize: '9px',
              fontWeight: showTrades ? 700 : 400,
              cursor: 'pointer',
              lineHeight: '1.5',
              textTransform: 'uppercase',
            }}
          >
            TRADES
          </button>
        </div>}
      </div>

      {/* Body */}
      <div ref={containerRef} style={{ flex: 1, position: 'relative', minHeight: 0 }}>
        {!hasData && (
          <div className="text-fg-dim" role={historical ? (archive.error ? 'alert' : 'status') : undefined} style={{
            position: 'absolute',
            inset: 0,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontSize: '11px',
            fontStyle: 'italic',
          }}>
            {emptyMessage}
          </div>
        )}
        {hasData && (
          <canvas
            ref={canvasRef}
            onMouseMove={handleMouseMove}
            onMouseLeave={handleMouseLeave}
            style={{ display: 'block', width: '100%', height: '100%' }}
          />
        )}

        {/* Color-scale legend — static HTML overlay, top-left inside the plot.
            Reads the last-drawn maxQty from geomRef (may be null before the
            first paint → guarded). Pure HTML, never touches the canvas. */}
        {hasData && geom && (
          <div
            aria-label="color scale legend"
            style={{
              position: 'absolute',
              top: '6px',
              left: `${geom.gutterWidth + 6}px`,
              display: 'flex',
              alignItems: 'center',
              gap: '5px',
              padding: '2px 5px',
              background: 'rgba(8, 12, 29, 0.72)',
              border: `1px solid ${BORDER}`,
              borderRadius: '3px',
              fontSize: '8px',
              color: TEXT_DIM,
              pointerEvents: 'none',
              lineHeight: 1,
              userSelect: 'none',
            }}
          >
            <span style={{ textTransform: 'uppercase' }}>{scale}</span>
            <span>0</span>
            <span
              style={{
                display: 'inline-block',
                width: '54px',
                height: '7px',
                borderRadius: '2px',
                background: `linear-gradient(to right, ${hexToRgba(BID_COLOR, 0.08)}, ${hexToRgba(BID_COLOR, 0.9)})`,
              }}
            />
            <span>{geom.maxQty > 0 ? formatQty(geom.maxQty) : '—'}</span>
          </div>
        )}

        {/* Hover crosshair + tooltip — absolutely-positioned HTML overlays,
            driven purely by `hoverInfo` state. NOT drawn on the canvas, so
            hovering never repaints (see hoverInfo comment above). */}
        {hasData && hoverInfo && geom && (
          <>
            {/* Vertical crosshair line */}
            <div
              className="bg-fg-dim/30"
              style={{
                position: 'absolute',
                left: `${hoverInfo.x}px`,
                top: 0,
                width: '1px',
                height: '100%',
                pointerEvents: 'none',
              }}
            />
            {/* Horizontal crosshair line */}
            <div
              className="bg-fg-dim/30"
              style={{
                position: 'absolute',
                top: `${hoverInfo.y}px`,
                left: `${geom.gutterWidth}px`,
                right: 0,
                height: '1px',
                pointerEvents: 'none',
              }}
            />
            {/* Tooltip — flips to stay inside the container near the edges. */}
            <div
              role="tooltip"
              style={{
                position: 'absolute',
                left: hoverInfo.x > geom.width / 2 ? undefined : `${hoverInfo.x + 12}px`,
                right: hoverInfo.x > geom.width / 2 ? `${geom.width - hoverInfo.x + 12}px` : undefined,
                top: hoverInfo.y > geom.height / 2 ? undefined : `${hoverInfo.y + 12}px`,
                bottom: hoverInfo.y > geom.height / 2 ? `${geom.height - hoverInfo.y + 12}px` : undefined,
                background: 'rgba(8, 12, 29, 0.95)',
                border: `1px solid ${BORDER}`,
                borderRadius: '3px',
                padding: '4px 6px',
                fontSize: '9px',
                fontFamily: 'monospace',
                color: TEXT_DIM,
                pointerEvents: 'none',
                whiteSpace: 'nowrap',
                zIndex: 5,
                lineHeight: 1.5,
              }}
            >
              <div style={{ color: PRICE_COLOR }}>{formatPriceLevel(hoverInfo.cell.bucketPrice)}</div>
              <div>{formatTimeMs(hoverInfo.cell.ts)}</div>
              <div style={{ color: BID_COLOR }}>bid {formatQty(hoverInfo.cell.bid)}</div>
              <div style={{ color: ASK_COLOR }}>ask {formatQty(hoverInfo.cell.ask)}</div>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

// ── Color helper ─────────────────────────────────────────────────────────
function hexToRgba(hex: string, alpha: number) {
  const r = parseInt(hex.slice(1, 3), 16)
  const g = parseInt(hex.slice(3, 5), 16)
  const b = parseInt(hex.slice(5, 7), 16)
  return `rgba(${r}, ${g}, ${b}, ${clamp01(alpha)})`
}

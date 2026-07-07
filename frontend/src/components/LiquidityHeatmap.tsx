import { useCallback, useEffect, useRef, useState } from 'react'
import useStore from '../hooks/useStore'
import useDepthHistory, { columnFromApiRow, isDepthHistorySeeded, seedDepthHistory } from '../hooks/useDepthHistory'
import type { Column } from '../hooks/useDepthHistory'
import { formatPriceLevel, formatQty, formatTimeMs } from '../utils/format'

const DEPTH_HISTORY_API = '/api/dom/depth-history'

// ── Visual constants ────────────────────────────────────────────────────
const TEXT_DIM = '#94a3b8'
const BORDER = '#1e293b'
const BID_COLOR = '#3b82f6'  // --color-dom-bid
const ASK_COLOR = '#f43f5e'  // --color-dom-ask
const PRICE_COLOR = '#f59e0b' // --color-dom-price
const BG_COLOR = '#0b1220'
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
// Maps a single aggressive trade to canvas coordinates using the SAME
// wall-clock time → x and price → y math the heatmap's draw() uses for cells
// and the price line. x is proportional to the trade timestamp within the
// visible time window (so a trade sits under the cells sampled at the same
// instant, and real time gaps leave real horizontal space). Returns null when
// the trade falls outside the visible time window (± tolerance) or the visible
// price window — callers skip those trades. Kept pure so the alignment math is
// testable outside the canvas closure.
export interface TradeXYContext {
  windowStart: number   // ts of the left edge of the visible window (ms)
  windowMs: number      // visible window duration = cols * sampleIntervalMs
  gutterWidth: number
  plotWidth: number     // width - gutterWidth
  nominalCellW: number  // plotWidth / cols — width of one 1-sample slot
  topBucket: number
  bucketSize: number
  rowHeight: number
  height: number
  sampleIntervalMs: number
}

// Shared wall-clock time → x mapping, used IDENTICALLY by the cell-draw loop,
// `tradeToXY`, and `cellFromXY` so trade dots, hover, and painted cells never
// drift apart. Reserves half a cell of margin on BOTH ends of the axis (see
// `mapTsToX` doc below for why) — `xOfTs(windowStart)` and `xOfTs(windowEnd)`
// land at the fully-inside edges of the newest/oldest strip rather than at the
// canvas edge (which would clip/bleed a half-cell).
export function mapTsToX(
  ts: number,
  windowStart: number,
  windowMs: number,
  gutterWidth: number,
  plotWidth: number,
  nominalCellW: number,
): number {
  // Reserve nominalCellW/2 of margin on each side so the centered strip at
  // windowStart/windowEnd renders fully inside the plot instead of half off
  // one edge. Guard against a panel too small to fit even one cell.
  const usableW = Math.max(0, plotWidth - nominalCellW)
  // Defensive: a non-positive windowMs would divide to NaN/Infinity. All current
  // callers guard windowMs > 0, but this is an exported helper — pin to the left
  // (windowStart) edge rather than emit a garbage coordinate.
  if (!(windowMs > 0)) return gutterWidth + nominalCellW / 2
  return gutterWidth + nominalCellW / 2 + ((ts - windowStart) / windowMs) * usableW
}

export function tradeToXY(
  trade: { timestamp: number; price: number },
  ctx: TradeXYContext,
): { x: number; y: number } | null {
  const {
    windowStart, windowMs, gutterWidth, plotWidth, nominalCellW,
    topBucket, bucketSize, rowHeight, height, sampleIntervalMs,
  } = ctx
  if (windowMs <= 0 || plotWidth <= 0) return null

  const windowEnd = windowStart + windowMs
  // Extend the accepted window by 2x the sample interval: trade timestamps
  // are Binance SERVER time while live column ts are the client's
  // `Date.now()`, so the tolerance must absorb clock skew on top of the
  // ~1s sampling lag — not just the lag alone.
  const tol = 2 * sampleIntervalMs
  if (trade.timestamp < windowStart - tol || trade.timestamp > windowEnd + tol) return null

  // Clamp into the window so a just-arrived trade within tolerance pins to the
  // right edge instead of overshooting past the plot.
  const ts = Math.max(windowStart, Math.min(windowEnd, trade.timestamp))
  const x = mapTsToX(ts, windowStart, windowMs, gutterWidth, plotWidth, nominalCellW)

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
  plotWidth: number
  rowHeight: number
  topBucket: number
  rowCount: number
  bucketSize: number
  maxQty: number
  width: number
  height: number
  windowStart: number   // ts of the left edge (ms)
  windowMs: number      // visible window duration
  nominalCellW: number  // plotWidth / cols — width of one 1-sample slot
}

export interface HeatmapCell {
  colIndex: number
  ts: number
  bucketPrice: number
  bid: number
  ask: number
}

// Inverse of the wall-clock forward mapping used by draw():
//   forward: x = mapTsToX(ts, windowStart, windowMs, gutterWidth, plotWidth, nominalCellW)  (cell center)
//            rowIdx = round((topBucket - bucketPrice)/bucketSize) → y = rowIdx*rowHeight
// Inverts x → ts, then pins to the column whose center is nearest the cursor,
// but only within half a nominal cell (so hovering inside a time gap — where no
// column is within half a cell — returns null instead of snapping to a distant
// column). Since bucketPrice and topBucket are both exact multiples of
// bucketSize, the row round is a no-op integer, so the inverse names the SAME
// bucket the fill drew. Returns null in the gutter, out of plot bounds, in a
// gap, or when geom is unset.
export function cellFromXY(
  mouseX: number,
  mouseY: number,
  geom: HeatmapGeom | null,
  columns: Column[],
): HeatmapCell | null {
  if (!geom) return null
  const { gutterWidth, plotWidth, rowHeight, topBucket, rowCount, bucketSize, windowStart, windowMs, nominalCellW } = geom
  if (mouseX < gutterWidth) return null
  if (plotWidth <= 0 || rowHeight <= 0 || windowMs <= 0) return null
  if (mouseX > gutterWidth + plotWidth) return null

  const rowIdx = Math.floor(mouseY / rowHeight)
  if (rowIdx < 0 || rowIdx >= rowCount) return null

  const windowEnd = windowStart + windowMs

  // Nearest column center in x-space. Columns index the LIVE array directly, so
  // there is no stale-snapshot index to guard (unlike the old index-based map).
  let bestIdx = -1
  let bestDx = Infinity
  for (let i = 0; i < columns.length; i++) {
    // Skip columns outside the visible window — draw() only paints columns
    // with ts in [windowStart, windowEnd]; the count-based tail-slice can
    // include a column just below windowStart (span slightly > windowMs), and
    // without this guard it could be selected as "nearest" near the left edge,
    // surfacing a tooltip for a column that was never painted.
    if (columns[i].ts < windowStart || columns[i].ts > windowEnd) continue
    const x = mapTsToX(columns[i].ts, windowStart, windowMs, gutterWidth, plotWidth, nominalCellW)
    const dx = Math.abs(x - mouseX)
    if (dx < bestDx) {
      bestDx = dx
      bestIdx = i
    }
  }
  // No column within half a cell of the cursor → gap (or empty) → no tooltip.
  if (bestIdx < 0 || bestDx > nominalCellW / 2) return null

  const bucketPrice = topBucket - rowIdx * bucketSize
  const col = columns[bestIdx]
  const depth = col.buckets.get(bucketPrice)
  return {
    colIndex: bestIdx,
    ts: col.ts,
    bucketPrice,
    bid: depth ? depth.bid : 0,
    ask: depth ? depth.ask : 0,
  }
}

export default function LiquidityHeatmap() {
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

  const { columns, connected, revision } = useDepthHistory({
    maxCols: activeWindow.cols,
    bucketSize,
    sampleIntervalMs: SAMPLE_INTERVAL_MS,
  })

  const canvasRef = useRef<HTMLCanvasElement>(null)
  const containerRef = useRef<HTMLDivElement>(null)

  // Draw geometry snapshot for hover hit-testing (recorded at end of draw()).
  // A ref — NOT state — so recording it never triggers a re-render/redraw.
  const geomRef = useRef<HeatmapGeom | null>(null)

  // Hover overlay state. CRITICAL: this is intentionally NOT in the `draw`
  // useCallback deps NOR the redraw effect deps — the crosshair + tooltip are
  // pure HTML overlays, so moving the mouse must never repaint the canvas
  // (that would be a redraw storm and could reintroduce the freeze class).
  const [hoverInfo, setHoverInfo] = useState<{ x: number; y: number; cell: HeatmapCell } | null>(null)

  // ── Historical backfill seed ──────────────────────────────────────────
  // On mount, on bucket change, AND on WINDOW ENLARGE, best-effort fetch the
  // reconstructed historical depth grid and SEED the ring buffer so the
  // heatmap shows history immediately instead of cold-starting empty. The
  // module singleton tracks the largest window already seeded per bucket size,
  // so `isDepthHistorySeeded(bucketSize, windowMs)` short-circuits the fetch
  // unless this window is LARGER than what has already been backfilled — a
  // 2m→20m switch fetches the extra older history; a 20m→2m switch does not.
  useEffect(() => {
    const windowMs = activeWindow.cols * SAMPLE_INTERVAL_MS
    // Already seeded this bucket with an equal-or-larger window (even by an
    // empty-columns response) — skip the redundant network fetch.
    if (isDepthHistorySeeded(bucketSize, windowMs)) return

    const ctrl = new AbortController()
    let cancelled = false

    fetch(`${DEPTH_HISTORY_API}?window=${windowKey}&bucket=${bucketSize}`, { signal: ctrl.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((json) => {
        // available:false is intentionally NOT recorded as seeded (early
        // return skips seedDepthHistory) so backfill retries on a later
        // mount once the recorder has data — do not "fix" this into a
        // seeded no-op.
        if (cancelled || !json || json.available !== true) return
        // Defensive: ignore a payload bucketed differently than requested.
        if (typeof json.bucket_size === 'number' && json.bucket_size !== bucketSize) return
        const rows: unknown[] = Array.isArray(json.columns) ? json.columns : []
        const cols = rows
          .map((r) => columnFromApiRow(r as never))
          .filter((c): c is Column => c !== null)
        // Always seed (even with an empty `cols` array) — `seedDepthHistory`
        // records the seeded window regardless of column count so a remount
        // at the same-or-smaller window does not re-fetch.
        seedDepthHistory(bucketSize, windowMs, cols)
      })
      .catch(() => {
        // Silent — history is best-effort augmentation; live path continues.
      })

    return () => {
      cancelled = true
      ctrl.abort()
    }
    // Re-fetch on bucket change or window key change; the seeded-window guard
    // above makes it a no-op unless the window actually grew.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bucketSize, windowKey])

  const handleWindow = (k: string) => {
    if (k === windowKey) return
    setWindowKey(k)
    localStorage.setItem(LS_WINDOW_KEY, k)
  }
  const handleBucket = (b: number) => {
    if (b === bucketSize) return
    setBucketSize(b)
    localStorage.setItem(LS_BUCKET_KEY, String(b))
  }
  const handleScale = (s: 'log' | 'linear') => {
    if (s === scale) return
    setScale(s)
    localStorage.setItem(LS_SCALE_KEY, s)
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
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.clearRect(0, 0, width, height)
    ctx.fillStyle = BG_COLOR
    ctx.fillRect(0, 0, width, height)

    const lastCol = columns[columns.length - 1]
    const currentPrice = lastCol.price
    const currentBucket = Math.floor(currentPrice / bucketSize) * bucketSize

    const rowCount = VISIBLE_ROWS_HALF * 2 + 1
    const topBucket = currentBucket + VISIBLE_ROWS_HALF * bucketSize
    const gutterWidth = 64
    const plotWidth = width - gutterWidth
    if (plotWidth <= 0) {
      geomRef.current = null
      return
    }
    const rowHeight = height / rowCount

    // ── Wall-clock time axis ─────────────────────────────────────────────
    // x is proportional to a column's timestamp within a FIXED-duration window
    // anchored to the newest column on the right. Dense ~1s columns tile
    // continuously (they sit one nominal-cell apart), while a real time gap
    // (e.g. a WS reconnect) leaves genuine empty horizontal space instead of a
    // frozen pre-gap fill stretched across it.
    const nominalCellW = plotWidth / activeWindow.cols
    const windowMs = activeWindow.cols * SAMPLE_INTERVAL_MS
    const windowEnd = columns[columns.length - 1].ts // newest column → right edge
    const windowStart = windowEnd - windowMs
    // Margined mapping (see `mapTsToX`): reserves nominalCellW/2 on both ends
    // so the newest column's strip renders fully inside the right edge
    // (instead of half-clipped) and the oldest column's strip is flush to the
    // gutter (instead of bleeding into it).
    const xOfTs = (ts: number) => mapTsToX(ts, windowStart, windowMs, gutterWidth, plotWidth, nominalCellW)

    // Visible columns = those whose ts falls inside the window, plus maxQty for
    // normalization across exactly those columns.
    const visible: Column[] = []
    let maxQty = 0
    for (let i = 0; i < columns.length; i++) {
      const col = columns[i]
      if (col.ts < windowStart || col.ts > windowEnd) continue
      visible.push(col)
      for (const depth of col.buckets.values()) {
        if (depth.bid > maxQty) maxQty = depth.bid
        if (depth.ask > maxQty) maxQty = depth.ask
      }
    }

    // Gap shading — a subtle dim band spanning any interval between two
    // consecutive visible columns whose ts delta exceeds 2 samples, labeling it
    // as a DATA GAP (no book recorded) rather than blank canvas. Drawn before
    // the cells so real data always paints on top.
    for (let k = 1; k < visible.length; k++) {
      const prev = visible[k - 1]
      const next = visible[k]
      if (next.ts - prev.ts > 2 * SAMPLE_INTERVAL_MS) {
        const bandL = xOfTs(prev.ts) + nominalCellW / 2
        const bandR = xOfTs(next.ts) - nominalCellW / 2
        if (bandR > bandL) {
          ctx.fillStyle = 'rgba(148, 163, 184, 0.06)'
          ctx.fillRect(bandL, 0, bandR - bandL, height)
        }
      }
    }

    // Draw cells — each a fixed-width vertical strip CENTERED on xOfTs(ts).
    for (const col of visible) {
      const cx = xOfTs(col.ts)
      const x = cx - nominalCellW / 2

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
          ctx.fillRect(x, y, nominalCellW + 0.5, hasBid ? rowHeight / 2 : rowHeight)
        }
        if (hasBid) {
          const alpha = normalize(depth.bid, maxQty, scale)
          ctx.fillStyle = hexToRgba(BID_COLOR, alpha)
          const by = hasAsk ? y + rowHeight / 2 : y
          ctx.fillRect(x, by, nominalCellW + 0.5, hasAsk ? rowHeight / 2 : rowHeight)
        }
      }

      // Unreliability marker: a subtle 2px amber tick at the top of any
      // column whose reconstructed book had a sequence gap (see backend
      // `gap` field). Purely additive — does not touch cell/price-line math.
      if (col.gap) {
        ctx.fillStyle = GAP_MARKER_COLOR
        ctx.fillRect(x, 0, nominalCellW + 0.5, 2)
      }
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
    ctx.fillStyle = TEXT_DIM
    ctx.font = '9px monospace'
    ctx.textAlign = 'right'
    ctx.textBaseline = 'middle'
    const labelStep = Math.max(1, Math.round(rowCount / 8))
    for (let r = 0; r < rowCount; r += labelStep) {
      const bucketPrice = topBucket - r * bucketSize
      const y = r * rowHeight + rowHeight / 2
      ctx.fillText(formatPriceLevel(bucketPrice), gutterWidth - 6, y)
    }

    // Time axis — three unobtrusive HH:MM:SS marks (start / mid / end) along
    // the bottom edge so the wall-clock span of the window is legible.
    ctx.textBaseline = 'bottom'
    const timeY = height - 1
    ctx.textAlign = 'left'
    ctx.fillText(formatTimeMs(windowStart), gutterWidth + 2, timeY)
    ctx.textAlign = 'center'
    ctx.fillText(formatTimeMs(windowStart + windowMs / 2), gutterWidth + plotWidth / 2, timeY)
    ctx.textAlign = 'right'
    ctx.fillText(formatTimeMs(windowEnd), width - 2, timeY)

    // ── Aggressive-trade overlay ──────────────────────────────────────────
    // Drawn LAST so dots sit on top of cells / price line / gap ticks / axis
    // labels. Trades are read at draw time via getState() rather than a store
    // subscription: subscribing to `aggressiveOrders` would trigger ~10
    // redraws/sec (the 100ms flush). The overlay instead refreshes on the
    // existing ~1s revision-driven redraw — acceptable latency for a
    // monitoring view. So `aggressiveOrders` is intentionally NOT in the deps.
    if (showTrades && columns.length > 0) {
      const trades = useStore.getState().aggressiveOrders
      const xyCtx: TradeXYContext = {
        windowStart,
        windowMs,
        gutterWidth,
        plotWidth,
        nominalCellW,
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
      plotWidth,
      rowHeight,
      topBucket,
      rowCount,
      bucketSize,
      maxQty,
      width,
      height,
      windowStart,
      windowMs,
      nominalCellW,
    }
    // `revision` is included so this callback identity — and therefore the
    // redraw effect below — changes on every sample, even though the
    // `columns` array reference from useDepthHistory can stay stable while
    // the buffer is below its window size (module singleton mutates in
    // place). Do not rely on `columns` identity alone to detect new data.
  }, [columns, revision, bucketSize, scale, showTrades, activeWindow.cols])

  const drawRef = useRef(draw)
  useEffect(() => {
    drawRef.current = draw
  }, [draw])

  // Mount-scoped: create the ResizeObserver once and keep it for the
  // component's lifetime — it always calls the latest `draw` via the ref.
  useEffect(() => {
    const container = containerRef.current
    if (!container) return

    const resizeObserver = new ResizeObserver(() => drawRef.current())
    resizeObserver.observe(container)

    return () => resizeObserver.disconnect()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Redraw when the data/config actually changes (roughly once per sample).
  // `revision` (not `columns` identity) is the reliable "new data" signal —
  // see the comment on `draw`'s deps above.
  useEffect(() => {
    draw()
  }, [columns, revision, bucketSize, scale, showTrades, connected, activeWindow.cols, draw])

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

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', opacity: connected ? 1 : 0.5, transition: 'opacity 0.3s ease' }}>
      {/* Controls bar */}
      <div className="border-b border-border bg-panel-alt" style={{
        padding: '4px 8px',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'flex-end',
        gap: '8px',
        flexShrink: 0,
      }}>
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
                background: w.key === windowKey ? '#1e3a5f' : 'transparent',
                color: w.key === windowKey ? '#60a5fa' : TEXT_DIM,
                border: `1px solid ${w.key === windowKey ? '#3b82f6' : BORDER}`,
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
                background: b === bucketSize ? '#1e3a5f' : 'transparent',
                color: b === bucketSize ? '#60a5fa' : TEXT_DIM,
                border: `1px solid ${b === bucketSize ? '#3b82f6' : BORDER}`,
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
                background: s === scale ? '#1e3a5f' : 'transparent',
                color: s === scale ? '#60a5fa' : TEXT_DIM,
                border: `1px solid ${s === scale ? '#3b82f6' : BORDER}`,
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
        <div role="group" aria-label="trades" style={{ display: 'flex', gap: '2px' }}>
          <button
            onClick={handleTrades}
            title="Toggle aggressive-trade overlay"
            aria-pressed={showTrades}
            style={{
              background: showTrades ? '#1e3a5f' : 'transparent',
              color: showTrades ? '#60a5fa' : TEXT_DIM,
              border: `1px solid ${showTrades ? '#3b82f6' : BORDER}`,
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
        </div>
      </div>

      {/* Body */}
      <div ref={containerRef} style={{ flex: 1, position: 'relative', minHeight: 0 }}>
        {!hasData && (
          <div className="text-fg-dim" style={{
            position: 'absolute',
            inset: 0,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontSize: '11px',
            fontStyle: 'italic',
          }}>
            Accumulating liquidity…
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
              background: 'rgba(11, 18, 32, 0.72)',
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
                background: 'rgba(11, 18, 32, 0.95)',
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

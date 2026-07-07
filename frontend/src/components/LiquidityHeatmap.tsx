import { useCallback, useEffect, useRef, useState } from 'react'
import useDepthHistory, { columnFromApiRow, isDepthHistorySeeded, seedDepthHistory } from '../hooks/useDepthHistory'
import type { Column } from '../hooks/useDepthHistory'
import { formatPriceLevel } from '../utils/format'

const DEPTH_HISTORY_API = '/api/dom/depth-history'

// ── Visual constants ────────────────────────────────────────────────────
const TEXT_DIM = '#94a3b8'
const BORDER = '#1e293b'
const BID_COLOR = '#3b82f6'  // --color-dom-bid
const ASK_COLOR = '#f43f5e'  // --color-dom-ask
const PRICE_COLOR = '#f59e0b' // --color-dom-price
const BG_COLOR = '#0b1220'
const GAP_MARKER_COLOR = '#f59e0b' // amber — reconstructed-book sequence gap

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

const LS_WINDOW_KEY = 'rtbflow_liquidity_heatmap_window'
const LS_BUCKET_KEY = 'rtbflow_liquidity_heatmap_bucket'
const LS_SCALE_KEY = 'rtbflow_liquidity_heatmap_scale'

// Number of price buckets visible above/below current price row (visible window).
const VISIBLE_ROWS_HALF = 20

function clamp01(v: number) {
  if (v < 0) return 0
  if (v > 1) return 1
  return v
}

function normalize(qty: number, maxQty: number, scale: 'log' | 'linear') {
  if (maxQty <= 0 || qty <= 0) return 0
  if (scale === 'linear') return clamp01(qty / maxQty)
  return clamp01(Math.log1p(qty) / Math.log1p(maxQty))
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

  const activeWindow = WINDOWS.find((w) => w.key === windowKey) || WINDOWS[0]

  const { columns, connected, revision } = useDepthHistory({
    maxCols: activeWindow.cols,
    bucketSize,
    sampleIntervalMs: 1000,
  })

  const canvasRef = useRef<HTMLCanvasElement>(null)
  const containerRef = useRef<HTMLDivElement>(null)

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
    if (isDepthHistorySeeded(bucketSize)) return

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
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bucketSize])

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
    if (columns.length === 0) return

    const dpr = window.devicePixelRatio || 1
    const width = container.clientWidth
    const height = container.clientHeight
    if (width === 0 || height === 0) return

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
    if (plotWidth <= 0) return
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
    // `revision` is included so this callback identity — and therefore the
    // redraw effect below — changes on every sample, even though the
    // `columns` array reference from useDepthHistory can stay stable while
    // the buffer is below its window size (module singleton mutates in
    // place). Do not rely on `columns` identity alone to detect new data.
  }, [columns, revision, bucketSize, scale, activeWindow.cols])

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
  }, [columns, revision, bucketSize, scale, connected, activeWindow.cols, draw])

  const hasData = columns.length > 0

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
          <canvas ref={canvasRef} style={{ display: 'block', width: '100%', height: '100%' }} />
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

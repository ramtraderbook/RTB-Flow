import { useEffect, useState } from 'react'
import useStore from './useStore'

// ── Types ────────────────────────────────────────────────────────────────

export interface BucketDepth {
  bid: number
  ask: number
}

export interface Column {
  ts: number
  price: number
  buckets: Map<number, BucketDepth>
}

export interface DepthHistoryOptions {
  /**
   * Sampling cadence in ms. NOTE: the underlying store subscription is
   * created once (module-scoped, app-lifetime) by whichever mount calls
   * `ensureSubscription()` first — later mounts passing a different value
   * do NOT change the already-running throttle. Effectively bound once for
   * the app lifetime by the first mount.
   */
  sampleIntervalMs?: number
  maxCols?: number
  bucketSize?: number
}

export interface DepthHistorySnapshot {
  columns: Column[]
  connected: boolean
  /** Monotonically increasing counter bumped on every buffer mutation
   * (sample append or bucket-size reset). Use this — not `columns` array
   * identity — to detect "new data arrived", since the module singleton
   * mutates `columns` in place and its reference can stay stable across
   * renders while content changes. */
  revision: number
}

// Largest window offered by the UI (see LiquidityHeatmap WINDOWS) — the ring
// buffer capacity must cover it regardless of which window is active, so
// switching windows never has to re-accumulate.
const MAX_COLS = 1200

/**
 * Module-level singleton ring buffer of DOM depth snapshots, sampled at a
 * fixed cadence from the live `dom_update` feed already consumed via
 * useStore. Living outside the hook means the buffer survives component
 * unmount (tab switches, window-size changes) for the lifetime of the app —
 * only the last-N-columns window and the per-hook re-render listener are
 * scoped to the component. No backend or WebSocket handler changes.
 */
interface ModuleState {
  bucketSize: number
  columns: Column[]
  lastSampleAt: number
  subscribed: boolean
  listeners: Set<() => void>
  /** Bumped on every mutation of `columns` (append or reset) — see
   * `DepthHistorySnapshot.revision` for why this exists. */
  revision: number
}

const moduleState: ModuleState = {
  bucketSize: 100,
  columns: [],
  lastSampleAt: 0,
  subscribed: false,
  listeners: new Set(),
  revision: 0,
}

function buildColumn(bucketSize: number): Column | null {
  const state = useStore.getState()
  const dom = state.dom
  const price = state.price?.last

  if (!dom || !Array.isArray(dom.bids) || !Array.isArray(dom.asks)) return null
  if (dom.bids.length === 0 && dom.asks.length === 0) return null
  if (!price) return null

  const buckets = new Map<number, BucketDepth>()

  for (const entry of dom.bids) {
    if (!Array.isArray(entry)) continue
    const p = Number(entry[0])
    const q = Number(entry[1])
    if (!Number.isFinite(p) || !Number.isFinite(q)) continue
    const key = Math.floor(p / bucketSize) * bucketSize
    const cur = buckets.get(key) || { bid: 0, ask: 0 }
    cur.bid += q
    buckets.set(key, cur)
  }

  for (const entry of dom.asks) {
    if (!Array.isArray(entry)) continue
    const p = Number(entry[0])
    const q = Number(entry[1])
    if (!Number.isFinite(p) || !Number.isFinite(q)) continue
    const key = Math.floor(p / bucketSize) * bucketSize
    const cur = buckets.get(key) || { bid: 0, ask: 0 }
    cur.ask += q
    buckets.set(key, cur)
  }

  if (buckets.size === 0) return null

  return { ts: Date.now(), price, buckets }
}

/** Attempts to append a column for the current module bucketSize. Returns
 * whether a column was actually produced — callers must only advance the
 * sample-throttle clock on success, otherwise a run of rejected samples
 * (e.g. dom/price not ready yet) silently burns the sampling window. */
function sample(): boolean {
  const col = buildColumn(moduleState.bucketSize)
  if (!col) return false
  moduleState.columns.push(col)
  if (moduleState.columns.length > MAX_COLS) {
    moduleState.columns.splice(0, moduleState.columns.length - MAX_COLS)
  }
  moduleState.revision += 1
  return true
}

function notifyListeners() {
  moduleState.listeners.forEach((cb) => cb())
}

/** Changing the bucket size is a genuine re-aggregation — old columns used a
 * different bucketing and would render incorrectly if kept, so the buffer
 * resets. Window (maxCols) changes do NOT go through this path — they only
 * affect how many of the buffered columns the component slices off. */
function setBucketSize(bs: number) {
  if (bs === moduleState.bucketSize) return
  moduleState.bucketSize = bs
  moduleState.columns = []
  moduleState.lastSampleAt = 0
  moduleState.revision += 1
  notifyListeners()
}

function ensureSubscription(sampleIntervalMs: number) {
  if (moduleState.subscribed) return
  moduleState.subscribed = true
  useStore.subscribe((state, prevState) => {
    if (state.dom === prevState.dom && state.price.last === prevState.price.last) return

    const now = Date.now()
    if (now - moduleState.lastSampleAt < sampleIntervalMs) return

    const produced = sample()
    if (produced) {
      moduleState.lastSampleAt = now
      notifyListeners()
    }
  })
}

/** Test-only escape hatch — resets the shared buffer between test cases so
 * they don't leak state into each other. Does not tear down the store
 * subscription (it's meant to live for the app/test-process lifetime). */
export function __resetDepthHistoryForTest() {
  moduleState.columns = []
  moduleState.bucketSize = 100
  moduleState.lastSampleAt = 0
  moduleState.listeners.clear()
  moduleState.revision = 0
}

export default function useDepthHistory(options: DepthHistoryOptions = {}): DepthHistorySnapshot {
  const { sampleIntervalMs = 1000, maxCols = 120, bucketSize = 100 } = options

  const connected = useStore((s) => s.connected)
  const [, forceTick] = useState(0)

  useEffect(() => {
    setBucketSize(bucketSize)
    ensureSubscription(sampleIntervalMs)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bucketSize])

  useEffect(() => {
    const listener = () => forceTick((t) => t + 1)
    moduleState.listeners.add(listener)
    return () => {
      moduleState.listeners.delete(listener)
    }
  }, [])

  const all = moduleState.columns
  const columns = all.length > maxCols ? all.slice(all.length - maxCols) : all

  return { columns, connected, revision: moduleState.revision }
}

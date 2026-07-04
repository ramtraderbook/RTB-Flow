/**
 * workspaceStore.ts — cross-column placement state for the dockable workspace
 * (Stage 2: any panel, any of columns 1-5).
 *
 * Stage 1 only tracked Column 5's order + size (`rtb.workspace.v1`). Stage 2
 * replaces that with a flat placement map keyed by `panelId`:
 *   `Record<panelId, { column, order, size? }>`
 * persisted under a NEW key, `rtb.workspace.v2` — `rtb.workspace.v1` is left
 * on disk untouched (Stage 1 rollback stays readable) and is migrated
 * defensively into v2 shape the first time v2 is absent.
 *
 * Gated by `uiStore.workspaceMode` (`'fixed' | 'dockable'`) — this store has
 * no notion of the mode flag itself, it only holds/persists placement data
 * for when dockable mode is active. Isolated from `rtb.dashboard.colVisible.v1`
 * and `rtb.column5.visibleTables.v2` — nothing in this file ever reads or
 * writes those keys.
 *
 * Defensive load mirrors `uiStore`'s `loadColVisible` pattern: try/catch
 * JSON, version check, drop unknown panel ids, fall back missing/invalid
 * fields to registry defaults, clamp height to [MIN, MAX], drop non-finite
 * values, re-normalize each column's `order` to a contiguous `0..n`
 * sequence. Never throws.
 */
import { create } from 'zustand'
import { PANEL_REGISTRY, type PanelDef } from '../config/panelRegistry'

const STORAGE_KEY_V2 = 'rtb.workspace.v2'
const STORAGE_KEY_V1 = 'rtb.workspace.v1'
const VERSION = 2 as const

export const MIN = 120
export const MAX = 1200

export interface PanelSize {
  height?: number
}

export interface PlacementEntry {
  column: number
  order: number
  size?: PanelSize
}

export type Placement = Record<string, PlacementEntry>

export interface MutateOpts {
  /**
   * Skip the `localStorage` write for this call — used by `onDragOver`'s
   * live cross-column reflow (per design: persist once on `onDragEnd`, not
   * on every drag-over frame). `onDragEnd` follows up with `persistNow()`.
   */
  skipPersist?: boolean
}

export interface WorkspaceState {
  version: 2
  placement: Placement
  movePanel: (panelId: string, targetColumn: number, targetIndex: number, opts?: MutateOpts) => void
  reorderInColumn: (column: number, fromIndex: number, toIndex: number, opts?: MutateOpts) => void
  setSize: (panelId: string, height: number) => void
  /** Persists the CURRENT in-memory placement — used to commit a drag that was live-updated with `skipPersist`. */
  persistNow: () => void
  reset: () => void
}

function registryMap(): Map<string, PanelDef> {
  return new Map(PANEL_REGISTRY.map((p) => [p.panelId, p]))
}

function clampHeight(h: number): number | undefined {
  if (!Number.isFinite(h)) return undefined
  return Math.min(MAX, Math.max(MIN, h))
}

/** Placement built purely from registry defaults (no persisted data). */
function registryDefaults(): Placement {
  const placement: Placement = {}
  for (const p of PANEL_REGISTRY) {
    placement[p.panelId] = { column: p.defaultColumn, order: p.defaultOrder }
  }
  return placement
}

/**
 * Re-normalizes each column's `order` values to a contiguous `0..n`
 * sequence, sorted by the current `order` value (ties broken by the
 * panel's registry `defaultOrder`, for determinism). Preserves `size`.
 */
function normalizeColumns(placement: Placement): Placement {
  const registry = registryMap()
  const byColumn = new Map<number, string[]>()
  for (const [panelId, entry] of Object.entries(placement)) {
    const list = byColumn.get(entry.column) ?? []
    list.push(panelId)
    byColumn.set(entry.column, list)
  }
  const next: Placement = {}
  for (const ids of byColumn.values()) {
    ids.sort((a, b) => {
      const diff = placement[a].order - placement[b].order
      if (diff !== 0) return diff
      return (registry.get(a)?.defaultOrder ?? 0) - (registry.get(b)?.defaultOrder ?? 0)
    })
    ids.forEach((id, idx) => {
      next[id] = { ...placement[id], order: idx }
    })
  }
  return next
}

/**
 * Defensively merges a raw (possibly corrupt/partial) `placement` object
 * against `PANEL_REGISTRY`. Any known registry panel absent from `raw`, or
 * with an invalid `column` (not an integer 1-5), falls back to its registry
 * default. Unknown panel ids in `raw` are simply never visited (dropped).
 * Never throws.
 */
function mergePlacement(raw: unknown): Placement {
  const registry = registryMap()
  const source: Record<string, any> = raw && typeof raw === 'object' ? (raw as Record<string, any>) : {}
  const merged: Placement = {}

  for (const [panelId, def] of registry) {
    const stored = source[panelId]
    let column = def.defaultColumn
    let order = def.defaultOrder
    let size: PanelSize | undefined

    if (stored && typeof stored === 'object') {
      const c = stored.column
      if (Number.isInteger(c) && c >= 1 && c <= 5) column = c

      const o = stored.order
      if (Number.isFinite(o)) order = o

      const h = stored.size?.height
      if (h !== undefined) {
        const clamped = clampHeight(h)
        if (clamped !== undefined) size = { height: clamped }
      }
    }

    merged[panelId] = size ? { column, order, size } : { column, order }
  }

  return normalizeColumns(merged)
}

/** Loads `rtb.workspace.v2`. Returns `null` if absent, corrupt, or wrong version (never throws). */
function loadPlacementV2(): Placement | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY_V2)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || parsed.version !== VERSION) return null
    return mergePlacement(parsed.placement)
  } catch {
    return null
  }
}

interface V1Shape {
  order: string[]
  sizes: Record<string, PanelSize>
}

/** Loads Stage 1's `rtb.workspace.v1` (col5 order-only). Returns `null` if absent/corrupt. */
function loadV1(): V1Shape | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY_V1)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || parsed.version !== 1) return null
    const order = Array.isArray(parsed.order) ? parsed.order.filter((id: unknown) => typeof id === 'string') : []
    const sizes = parsed.sizes && typeof parsed.sizes === 'object' ? parsed.sizes : {}
    return { order, sizes }
  } catch {
    return null
  }
}

/**
 * Migrates a Stage 1 (`rtb.workspace.v1`, col5 order-only) value into Stage
 * 2 placement shape: Column 5 panels keep their v1 relative order (and v1
 * size, if present); every other registered panel (columns 1-4, and any
 * col5 panel absent from the v1 order) falls back to its registry default
 * column/order. Never writes `v1` — only the caller persists the migrated
 * result as `v2`.
 */
function migrateV1ToV2(v1: V1Shape): Placement {
  const registry = registryMap()
  const placement: Placement = {}
  let idx = 0

  const col5FromV1 = v1.order.filter((id) => registry.get(id)?.defaultColumn === 5)
  for (const id of col5FromV1) {
    const h = v1.sizes[id]?.height
    const clamped = h !== undefined ? clampHeight(h) : undefined
    placement[id] = clamped !== undefined
      ? { column: 5, order: idx++, size: { height: clamped } }
      : { column: 5, order: idx++ }
  }

  for (const p of PANEL_REGISTRY) {
    if (p.defaultColumn === 5 && !(p.panelId in placement)) {
      placement[p.panelId] = { column: 5, order: idx++ }
    }
  }

  for (const p of PANEL_REGISTRY) {
    if (p.defaultColumn !== 5) {
      placement[p.panelId] = { column: p.defaultColumn, order: p.defaultOrder }
    }
  }

  return normalizeColumns(placement)
}

function persist(placement: Placement): void {
  try {
    localStorage.setItem(STORAGE_KEY_V2, JSON.stringify({ version: VERSION, placement }))
  } catch { /* ignore */ }
}

/**
 * Resolves the initial placement: v2 if present (defensively merged); else
 * v1 migrated into v2 shape (and persisted as v2, v1 left untouched); else
 * pure registry defaults. Never throws.
 */
function load(): Placement {
  const v2 = loadPlacementV2()
  if (v2) return v2

  const v1 = loadV1()
  if (v1) {
    const migrated = migrateV1ToV2(v1)
    persist(migrated)
    return migrated
  }

  return normalizeColumns(registryDefaults())
}

/**
 * Pure reducer: moves `panelId` to `targetColumn` at `targetIndex` among
 * that column's OTHER panels (index clamped to `[0, siblingCount]`), then
 * re-normalizes both the source and target columns' `order` sequences. No
 * store dependency — independently unit-testable and safe to call directly
 * from a `dnd-kit` `onDragOver`/`onDragEnd` handler. No-op (returns the
 * input placement unchanged, by reference) if `panelId` is unknown.
 */
export function movePanel(placement: Placement, panelId: string, targetColumn: number, targetIndex: number): Placement {
  if (!(panelId in placement)) return placement

  const next: Placement = { ...placement, [panelId]: { ...placement[panelId], column: targetColumn } }

  const siblingIds = Object.entries(next)
    .filter(([id, e]) => e.column === targetColumn && id !== panelId)
    .sort((a, b) => a[1].order - b[1].order)
    .map(([id]) => id)

  const clampedIndex = Math.max(0, Math.min(targetIndex, siblingIds.length))
  siblingIds.splice(clampedIndex, 0, panelId)
  siblingIds.forEach((id, idx) => {
    next[id] = { ...next[id], order: idx }
  })

  return normalizeColumns(next)
}

/**
 * Pure reducer: reorders `column`'s panels, moving the panel at `fromIndex`
 * to `toIndex` (both indices scoped to that column's own panel list), then
 * re-normalizes that column's `order` sequence. Other columns are
 * untouched. No-op for equal/out-of-range indices.
 */
export function reorderInColumn(placement: Placement, column: number, fromIndex: number, toIndex: number): Placement {
  const ids = Object.entries(placement)
    .filter(([, e]) => e.column === column)
    .sort((a, b) => a[1].order - b[1].order)
    .map(([id]) => id)

  if (
    fromIndex < 0 || fromIndex >= ids.length ||
    toIndex < 0 || toIndex >= ids.length ||
    fromIndex === toIndex
  ) {
    return placement
  }

  const [moved] = ids.splice(fromIndex, 1)
  ids.splice(toIndex, 0, moved)

  const next: Placement = { ...placement }
  ids.forEach((id, idx) => {
    next[id] = { ...next[id], order: idx }
  })
  return next
}

/**
 * Pure reducer: sets `panelId`'s persisted height, clamped to `[MIN, MAX]`.
 * No-op (returns the input placement unchanged) for an unknown panel, a
 * `'fixed'`-sizing panel (per design: fixed panels never resize), or a
 * non-finite height.
 */
export function setSize(placement: Placement, panelId: string, height: number): Placement {
  const entry = placement[panelId]
  if (!entry) return placement

  // Defensive default: an unregistered panelId (e.g. a standalone unit
  // test) is treated as resizable, mirroring PanelShell's own fallback.
  // Only an EXPLICITLY 'fixed'-sizing registered panel is a no-op here.
  const def = registryMap().get(panelId)
  if (def && def.sizing !== 'grow') return placement

  const clamped = clampHeight(height)
  if (clamped === undefined) return placement

  return { ...placement, [panelId]: { ...entry, size: { height: clamped } } }
}

const useWorkspaceStore = create<WorkspaceState>()((set) => ({
  version: VERSION,
  placement: load(),

  movePanel: (panelId, targetColumn, targetIndex, opts) => set((s) => {
    const next = movePanel(s.placement, panelId, targetColumn, targetIndex)
    if (next === s.placement) return s
    if (!opts?.skipPersist) persist(next)
    return { placement: next }
  }),

  reorderInColumn: (column, fromIndex, toIndex, opts) => set((s) => {
    const next = reorderInColumn(s.placement, column, fromIndex, toIndex)
    if (next === s.placement) return s
    if (!opts?.skipPersist) persist(next)
    return { placement: next }
  }),

  setSize: (panelId, height) => set((s) => {
    const next = setSize(s.placement, panelId, height)
    if (next === s.placement) return s
    persist(next)
    return { placement: next }
  }),

  persistNow: () => set((s) => {
    persist(s.placement)
    return s
  }),

  reset: () => set(() => {
    try {
      localStorage.removeItem(STORAGE_KEY_V2)
    } catch { /* ignore */ }
    return { placement: normalizeColumns(registryDefaults()) }
  }),
}))

export default useWorkspaceStore

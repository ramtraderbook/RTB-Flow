/**
 * workspaceStore.ts — cross-column placement state for the dockable workspace
 * (Stage 2: any panel, any of columns 1-5).
 *
 * Stage 1 only tracked Column 5's order + size (`rtb.workspace.v1`). Stage 2
 * replaces that with a flat placement map keyed by `panelId`:
 *   `Record<panelId, { column, order, size? }>`
 * persisted under a NEW key, `rtb.workspace.v2`. `rtb.workspace.v1` is
 * migrated defensively into v2 shape the first time v2 is absent, and is
 * left on disk untouched by every mutator EXCEPT `reset()` — C4 fix: `reset()`
 * clears BOTH `rtb.workspace.v2` AND `rtb.workspace.v1` (see the B3 fix on
 * `reset()` below), so "Restablecer diseño" stays durable across a reload
 * even when a Stage 1 value is still present. Outside of `reset()`, v1 is
 * never written or removed.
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
   * Skip the `localStorage` write for this call. Historically used by
   * `onDragOver`'s live cross-column reflow — since the judgment-day H3 fix
   * (`TradingPage.tsx` now commits placement ONLY on `onDragEnd`, via a
   * `DragOverlay` clone for the in-progress visual instead of a live
   * `placement` reflow, to avoid remounting heavy panels mid-drag), no
   * caller passes this anymore. Left in the public API — still a legitimate
   * "mutate without persisting yet" escape hatch (paired with `persistNow`)
   * for any future caller that needs the same pattern.
   */
  skipPersist?: boolean
}

export interface WorkspaceState {
  version: 2
  placement: Placement
  movePanel: (panelId: string, targetColumn: number, targetIndex: number, opts?: MutateOpts) => void
  reorderInColumn: (column: number, fromIndex: number, toIndex: number, opts?: MutateOpts) => void
  setSize: (panelId: string, height: number) => void
  /** Persists the CURRENT in-memory placement — pairs with a `skipPersist` mutation (see `MutateOpts`). */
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

      // T-e fix (judgment-day round 3): a persisted `size.height` used to be
      // kept/merged regardless of the panel's registry `sizing` — a
      // `'fixed'`-sizing panel (e.g. OB Depth, Volume Analysis) never
      // resizes (see `setSize`'s own no-op guard), so any `size` surviving
      // for it here was dead weight in every persisted blob, and a stale
      // value from before a panel's `sizing` was changed to `'fixed'` would
      // linger forever. Only `'grow'`-sizing panels keep a merged `size`.
      if (def.sizing === 'grow') {
        const h = stored.size?.height
        if (h !== undefined) {
          const clamped = clampHeight(h)
          if (clamped !== undefined) size = { height: clamped }
        }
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
 * v1 migrated into v2 shape (in memory only — NOT persisted here); else pure
 * registry defaults. Never throws.
 *
 * B4 fix: this used to eagerly `persist()` the v1->v2 migration result on
 * every load, which meant `fixed` mode (which never calls a mutator) still
 * wrote `rtb.workspace.v2` to localStorage just by importing this module.
 * The store has no notion of `workspaceMode` (by design, see file header),
 * so the fix is mutator-gated persistence instead of mode-gated: the
 * migrated placement is computed and returned for in-memory reads, but a
 * write only happens the first time the user actually interacts with a
 * mutator (`movePanel`/`reorderInColumn`/`setSize`/`persistNow`) — which in
 * practice only ever happens from the `dockable`-mode drag handlers.
 */
function load(): Placement {
  const v2 = loadPlacementV2()
  if (v2) return v2

  const v1 = loadV1()
  if (v1) return migrateV1ToV2(v1)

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
function isValidColumn(c: number): boolean {
  return Number.isInteger(c) && c >= 1 && c <= 5
}

export function movePanel(placement: Placement, panelId: string, targetColumn: number, targetIndex: number): Placement {
  // T1 fix: an out-of-range/non-integer `targetColumn` (e.g. a caller bug, or
  // a future collision-strategy edge case) used to be accepted verbatim,
  // silently placing a panel in a column that renders nowhere (invisible,
  // unrecoverable without a manual reset). Guard here — the ONLY entry point
  // that mutates `column` — so every caller (drag handlers, tests, future
  // code) is protected without needing to duplicate the check.
  if (!(panelId in placement) || !isValidColumn(targetColumn)) return placement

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
 * Ordered panelIds for one column, sourced directly from `placement` (no
 * `PANEL_REGISTRY` dependency — TradingPage.tsx layers registry lookups on
 * top when it needs full `PanelDef`s). Returns `[]` for an invisible column
 * (`colVisible[column] === false`), mirroring the "an invisible column is
 * always an empty list" gate used throughout the dockable render.
 */
export function orderedPanelIds(
  placement: Placement,
  colVisible: Record<number, boolean> | undefined,
  column: number,
): string[] {
  if (colVisible && !colVisible[column]) return []
  return Object.entries(placement)
    .filter(([, e]) => e.column === column)
    .sort((a, b) => a[1].order - b[1].order)
    .map(([id]) => id)
}

export interface DragMoveResolution {
  sourceColumn: number
  targetColumn: number
  sameColumn: boolean
  /** Index of `activeId` among `targetColumn`'s siblings (same-column: the full list incl. itself; cross-column: the target's OTHER panels). */
  fromIndex: number
  /** Resolved drop index, in the same scope as `fromIndex`. */
  toIndex: number
}

/**
 * Pure target-resolution for a dnd-kit drag (H1/H2): given the CURRENT
 * `placement` + `colVisible` and the `active`/`over` ids from a
 * `DragOverEvent`/`DragEndEvent`, resolves which column/index the active
 * panel should land at.
 *
 * H1 fix: with `closestCenter` (or any collision strategy), `over` can
 * resolve to a COLUMN's own droppable (`col-N`) rather than a sibling panel
 * — e.g. dropping near an edge, or onto an empty column. The old handlers
 * only ever looked up `over.id` among sibling PANEL ids, so a `col-N` over
 * id resolved to `findIndex(...) === -1` and the drop/reorder was silently
 * discarded. This resolver treats `over.id === 'col-N'` explicitly as "drop
 * at the end of column N".
 *
 * Returns `null` for: an unknown active panel, an unresolvable `over` id,
 * or a self-drop (`activeId === overId`) — all three are no-ops for the
 * caller.
 */
// T-d fix (judgment-day round 3): `resolveDragMove` used to trust ANY
// resolved `targetColumn` blindly — a hidden/invalid target (a column with
// `colVisible[targetColumn] === false`, e.g. hidden by a `colVisible` preset
// OR by focus mode, see `TradingPage.tsx`'s `focusScopedColVisible`) was
// still accepted, and the caller could dispatch a real `movePanel` into a
// column the user cannot even see. Reject it here — the single choke point
// both `handleDragEnd` (a real drag) and any future/direct caller go through.
function isHiddenColumn(colVisible: Record<number, boolean> | undefined, column: number): boolean {
  return colVisible !== undefined && colVisible[column] === false
}

export function resolveDragMove(
  placement: Placement,
  colVisible: Record<number, boolean> | undefined,
  activeId: string,
  overId: string,
  isBelow = false,
): DragMoveResolution | null {
  if (activeId === overId) return null

  const sourceColumn = placement[activeId]?.column
  if (sourceColumn == null) return null

  const overIsColumn = overId.startsWith('col-')
  let targetColumn: number | null
  if (overIsColumn) {
    const n = Number(overId.slice(4))
    targetColumn = Number.isFinite(n) ? n : null
  } else {
    targetColumn = placement[overId]?.column ?? null
  }
  if (targetColumn == null) return null
  if (isHiddenColumn(colVisible, targetColumn)) return null

  const sameColumn = sourceColumn === targetColumn
  const siblings = orderedPanelIds(placement, colVisible, targetColumn)
  const fromIndex = siblings.indexOf(activeId)

  let toIndex: number
  if (overIsColumn) {
    // Drop at the end of the column: same-column list already contains
    // `activeId` (last valid full-list index is length-1); cross-column
    // list does not contain it yet (movePanel's "OTHER panels" scope, so
    // appending is simply `length`).
    toIndex = sameColumn ? Math.max(0, siblings.length - 1) : siblings.length
  } else {
    const overIndex = siblings.indexOf(overId)
    if (overIndex === -1) {
      toIndex = siblings.length
    } else {
      // T-b fix (judgment-day round 3): dropping on a sibling panel used to
      // ALWAYS insert BEFORE it (`toIndex = overIndex`), ignoring which half
      // of the panel the pointer was actually over. `isBelow` (derived by the
      // caller from the pointer/rect midpoint, see `TradingPage.tsx`'s
      // `isDropBelow`) lets a drop on the LOWER half insert AFTER instead.
      const raw = isBelow ? overIndex + 1 : overIndex

      // T-b regression fix (judgment-day round 3 re-review): `raw` above is
      // computed in PRE-removal list coordinates — for the SAME-COLUMN case
      // `siblings` still contains `activeId` at `fromIndex`. But the actual
      // mutation (`reorderInColumn`) first `splice(fromIndex, 1)` (removing
      // the active panel) and THEN `splice(toIndex, 0, moved)` against that
      // ALREADY-SHRUNK array. For a FORWARD move (`fromIndex < raw`), the
      // removal shifts every index at/after `fromIndex` down by one, so the
      // literal `raw` index is one slot too far right (and `raw === siblings
      // .length` — the "insert after the last panel" case — could even land
      // out of bounds, tripping `reorderInColumn`'s guard into a silent
      // no-op). Subtract 1 to convert from pre-removal to post-removal
      // coordinates. Backward moves (`fromIndex >= raw`) are unaffected: the
      // removal happens AFTER the target slot, so post-removal indices there
      // are unchanged. Cross-column drops never hit this branch's siblings
      // scope containing `activeId`, so `movePanel`'s indexing is unaffected.
      toIndex = sameColumn && fromIndex < raw ? raw - 1 : raw
    }
  }

  return { sourceColumn, targetColumn, sameColumn, fromIndex, toIndex }
}

export type DragEndAction =
  | { type: 'reorder'; column: number; fromIndex: number; toIndex: number }
  | { type: 'move'; panelId: string; column: number; index: number }

/**
 * C1 (judgment-day round 1): the CORE decision logic of `handleDragEnd`
 * (`TradingPage.tsx`), extracted as a pure, framework-free function so it's
 * directly unit-testable — no dnd-kit `DragEndEvent`/`DndContext` needed
 * (jsdom has no reliable pointer sensor, per design's Testing Strategy note).
 *
 * Wraps `resolveDragMove` and decides WHICH single store action the caller
 * should dispatch, if any:
 *   - `overId === null` (drop resolved to no collision at all, e.g. I2's
 *     out-of-bounds cancel) -> `null` (no-op).
 *   - unresolvable `resolveDragMove` (unknown active panel, unresolvable
 *     `overId`, self-drop) -> `null` (no-op).
 *   - same-column, but the resolved index is a no-op (dropped on itself, or
 *     `over` wasn't found among siblings and already at that position) ->
 *     `null`.
 *   - same-column, real reorder -> `{ type: 'reorder', ... }`.
 *   - cross-column -> `{ type: 'move', ... }`.
 *
 * The caller (`TradingPage.tsx`'s `handleDragEnd`) is a thin adapter: read
 * the event, call this, dispatch the ONE matching store action.
 */
export function resolveDragEndAction(
  placement: Placement,
  colVisible: Record<number, boolean> | undefined,
  activeId: string,
  overId: string | null,
  isBelow = false,
): DragEndAction | null {
  if (overId === null) return null

  const res = resolveDragMove(placement, colVisible, activeId, overId, isBelow)
  if (!res) return null

  if (res.sameColumn) {
    if (res.fromIndex === -1 || res.toIndex === res.fromIndex) return null
    return { type: 'reorder', column: res.targetColumn, fromIndex: res.fromIndex, toIndex: res.toIndex }
  }

  return { type: 'move', panelId: activeId, column: res.targetColumn, index: res.toIndex }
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

  // B3 fix: `reset()` used to remove ONLY `rtb.workspace.v2`. If a Stage 1
  // `rtb.workspace.v1` value was still on disk, the NEXT page load (a fresh
  // `load()`, e.g. after a real browser reload) would find v2 absent, fall
  // through to the v1 migration branch, and resurrect the old Stage-1 order
  // — silently undoing the reset. Clearing BOTH keys makes "Restablecer
  // diseño" durable across reload: with neither key present, `load()` always
  // falls through to pure registry defaults.
  reset: () => set(() => {
    try {
      localStorage.removeItem(STORAGE_KEY_V2)
    } catch { /* ignore */ }
    try {
      localStorage.removeItem(STORAGE_KEY_V1)
    } catch { /* ignore */ }
    return { placement: normalizeColumns(registryDefaults()) }
  }),
}))

export default useWorkspaceStore

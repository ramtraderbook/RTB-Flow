/**
 * workspaceStore.ts — order/size state for the dockable Column 5 workspace.
 *
 * Pure data store: panel order + per-panel height. Gated by `uiStore.workspaceMode`
 * (`'fixed' | 'dockable'`) — this store itself has no notion of the mode flag,
 * it only holds and persists layout data for when dockable mode is active.
 *
 * Persist key: `rtb.workspace.v1`, isolated from `rtb.dashboard.colVisible.v1`
 * and `rtb.column5.visibleTables.v2` — corrupt/reset data here can never break
 * column or table visibility.
 *
 * Defensive load mirrors `uiStore`'s `loadColVisible` pattern: try/catch JSON,
 * version check, drop unknown panel ids, append new registry ids at the end,
 * clamp height to [MIN, MAX], drop non-finite values.
 */
import { create } from 'zustand'
import { PANEL_REGISTRY, defaultOrder } from '../config/panelRegistry'

const STORAGE_KEY = 'rtb.workspace.v1'
const VERSION = 1 as const

export const MIN = 120
export const MAX = 1200

export interface PanelSize {
  height?: number
}

export interface WorkspaceState {
  version: 1
  order: string[]
  sizes: Record<string, PanelSize>
  reorder: (order: string[]) => void
  setSize: (panelId: string, height: number) => void
  reset: () => void
}

function registryIds(): Set<string> {
  return new Set(PANEL_REGISTRY.map((t) => t.panelId))
}

function clampHeight(h: number): number | undefined {
  if (!Number.isFinite(h)) return undefined
  return Math.min(MAX, Math.max(MIN, h))
}

function defaults(): { order: string[]; sizes: Record<string, PanelSize> } {
  return { order: defaultOrder(), sizes: {} }
}

/**
 * Loads and defensively merges `rtb.workspace.v1` against `PANEL_REGISTRY`.
 * Never throws — any parse/shape problem falls back to registry defaults.
 */
function load(): { order: string[]; sizes: Record<string, PanelSize> } {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return defaults()

    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || parsed.version !== VERSION) {
      return defaults()
    }

    const known = registryIds()
    const storedOrder: unknown = parsed.order
    const storedSizes: unknown = parsed.sizes

    // Keep only known panel ids, preserving stored relative order, and dedupe
    // (a corrupt/hand-edited storage value could contain the same id twice,
    // which would otherwise produce duplicate React keys / a broken
    // SortableContext).
    const filtered = Array.isArray(storedOrder)
      ? storedOrder.filter((id): id is string => typeof id === 'string' && known.has(id))
      : []
    const order = [...new Set(filtered)]

    // Append any registry panel missing from the stored order (new panels).
    for (const id of known) {
      if (!order.includes(id)) order.push(id)
    }

    // Merge sizes: drop unknown ids and non-finite heights, clamp the rest.
    const sizes: Record<string, PanelSize> = {}
    if (storedSizes && typeof storedSizes === 'object') {
      for (const [id, size] of Object.entries(storedSizes as Record<string, unknown>)) {
        if (!known.has(id)) continue
        const height = (size as PanelSize | undefined)?.height
        if (height === undefined) continue
        const clamped = clampHeight(height)
        if (clamped !== undefined) sizes[id] = { height: clamped }
      }
    }

    return { order, sizes }
  } catch {
    return defaults()
  }
}

function persist(order: string[], sizes: Record<string, PanelSize>): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ version: VERSION, order, sizes }))
  } catch { /* ignore */ }
}

/**
 * Pure array-move reducer: moves the element at `from` to `to`, preserving
 * every other element's relative order. No store dependency — independently
 * unit-testable and safe to call directly from a `dnd-kit` `onDragEnd` handler.
 */
export function reorderArray(order: string[], from: number, to: number): string[] {
  if (
    from < 0 || from >= order.length ||
    to < 0 || to >= order.length ||
    from === to
  ) {
    return order.slice()
  }
  const next = order.slice()
  const [moved] = next.splice(from, 1)
  next.splice(to, 0, moved)
  return next
}

/**
 * Reorders `activeId` relative to `overId` within the VISIBLE subsequence
 * (`visibleIds`) of `fullOrder`, then splices the result back into the full
 * order in-place — hidden ids (present in `fullOrder` but absent from
 * `visibleIds`) keep their absolute slot instead of being displaced by the
 * splice (R7: a hidden panel restores its last known position).
 *
 * No-op (returns `fullOrder` unchanged, by reference) when `activeId` /
 * `overId` are equal or either is missing from `visibleIds` — this mirrors
 * the guard `onDragEnd` would otherwise need to apply before calling this.
 */
export function reorderVisibleWithinFull(
  fullOrder: string[],
  visibleIds: string[],
  activeId: string,
  overId: string
): string[] {
  if (activeId === overId) return fullOrder

  const visFrom = visibleIds.indexOf(activeId)
  const visTo = visibleIds.indexOf(overId)
  if (visFrom === -1 || visTo === -1) return fullOrder

  const reorderedVisible = reorderArray(visibleIds, visFrom, visTo)
  let visIdx = 0
  return fullOrder.map((id) => (visibleIds.includes(id) ? reorderedVisible[visIdx++] : id))
}

const useWorkspaceStore = create<WorkspaceState>()((set) => {
  const initial = load()

  return {
    version: VERSION,
    order: initial.order,
    sizes: initial.sizes,

    reorder: (order) => set((s) => {
      persist(order, s.sizes)
      return { order }
    }),

    setSize: (panelId, height) => set((s) => {
      const clamped = clampHeight(height)
      if (clamped === undefined) return s
      const sizes = { ...s.sizes, [panelId]: { height: clamped } }
      persist(s.order, sizes)
      return { sizes }
    }),

    reset: () => set(() => {
      try {
        localStorage.removeItem(STORAGE_KEY)
      } catch { /* ignore */ }
      const d = defaults()
      return { order: d.order, sizes: d.sizes }
    }),
  }
})

export default useWorkspaceStore

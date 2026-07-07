/**
 * Tests for workspaceStore.ts (Stage 2) — placement reducers, v1->v2
 * migration, defensive merge on corrupt/partial state, reset, and isolation
 * from `colVisible`/`column5.visibleTables`.
 *
 * The store reads `localStorage` and `PANEL_REGISTRY` at module-load time
 * (`create<WorkspaceState>()(...)` runs `load()` once), so each scenario
 * that needs a specific `localStorage` state resets modules via
 * `vi.resetModules()` and re-imports the store fresh.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { PANEL_REGISTRY } from '../config/panelRegistry'

const STORAGE_KEY_V2 = 'rtb.workspace.v2'
const STORAGE_KEY_V1 = 'rtb.workspace.v1'

async function freshStore() {
  vi.resetModules()
  const mod = await import('./workspaceStore')
  return mod.default
}

function registryDefaultPlacement() {
  const placement: Record<string, { column: number; order: number }> = {}
  for (const p of PANEL_REGISTRY) placement[p.panelId] = { column: p.defaultColumn, order: p.defaultOrder }
  return placement
}

beforeEach(() => {
  localStorage.clear()
})

afterEach(() => {
  localStorage.clear()
})

describe('workspaceStore — default load (no persisted state)', () => {
  it('placement matches registry defaults for every panel', async () => {
    const useWorkspaceStore = await freshStore()
    const placement = useWorkspaceStore.getState().placement
    for (const p of PANEL_REGISTRY) {
      expect(placement[p.panelId]).toEqual({ column: p.defaultColumn, order: p.defaultOrder })
    }
  })
})

describe('workspaceStore — movePanel (pure reducer, cross-column)', () => {
  it('reassigns the panel to the target column and re-normalizes both columns', async () => {
    const { movePanel } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const next = movePanel(placement, 'panel-dom', 1, 0)

    expect(next['panel-dom'].column).toBe(1)
    expect(next['panel-dom'].order).toBe(0)
    // Previous column-1 panels shifted down, still contiguous 0..n.
    const col1Orders = Object.entries(next)
      .filter(([, e]) => e.column === 1)
      .map(([, e]) => e.order)
      .sort((a, b) => a - b)
    expect(col1Orders).toEqual([...col1Orders.keys()])

    // Source column (2) re-normalized to a contiguous sequence too.
    const col2Orders = Object.entries(next)
      .filter(([, e]) => e.column === 2)
      .map(([, e]) => e.order)
      .sort((a, b) => a - b)
    expect(col2Orders).toEqual([...col2Orders.keys()])
  })

  it('is a no-op for an unknown panelId', async () => {
    const { movePanel } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const next = movePanel(placement, 'panel-ghost', 3, 0)
    expect(next).toBe(placement)
  })

  // S8 (judgment-day round 3): direct coverage for T1's out-of-range/
  // non-integer `targetColumn` guard on `movePanel` itself (previously only
  // exercised indirectly via a corrupt-localStorage merge scenario).
  it('T1: is a no-op for an out-of-range target column', async () => {
    const { movePanel } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(movePanel(placement, 'panel-dom', 6, 0)).toBe(placement)
  })

  it('T1: is a no-op for a non-integer target column', async () => {
    const { movePanel } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(movePanel(placement, 'panel-dom', 1.5, 0)).toBe(placement)
  })

  // S8: a hidden column (colVisible[N] === false) can never receive a
  // resolved drag action — defense in depth between `DockableColumn`'s
  // `useDroppable({ disabled: !isVisible })` (T4, UI/interaction layer) and
  // `resolveDragMove`'s own rejection (T-d, pure-logic layer).
  it('T4/T-d: a colVisible-hidden column never resolves a drag action, at either layer', async () => {
    const { resolveDragEndAction } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(resolveDragEndAction(placement, { 4: false }, 'panel-dom', 'col-4')).toBeNull()
  })

  it('inserts at the requested index among the target column siblings', async () => {
    const { movePanel } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const next = movePanel(placement, 'panel-trades', 2, 1)
    const col2Ids = Object.entries(next)
      .filter(([, e]) => e.column === 2)
      .sort((a, b) => a[1].order - b[1].order)
      .map(([id]) => id)
    expect(col2Ids[1]).toBe('panel-trades')
  })
})

describe('workspaceStore — reorderInColumn (pure reducer)', () => {
  it('reorders within one column and leaves other columns untouched', async () => {
    const { reorderInColumn } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const before5 = Object.entries(placement).filter(([, e]) => e.column === 5).length
    const next = reorderInColumn(placement, 4, 0, 2)

    const col4Ids = Object.entries(next)
      .filter(([, e]) => e.column === 4)
      .sort((a, b) => a[1].order - b[1].order)
      .map(([id]) => id)
    expect(col4Ids).toEqual(['panel-volume', 'panel-trades', 'panel-signals'])

    const after5 = Object.entries(next).filter(([, e]) => e.column === 5).length
    expect(after5).toBe(before5)
    for (const p of PANEL_REGISTRY.filter((p) => p.defaultColumn === 5)) {
      expect(next[p.panelId]).toEqual(placement[p.panelId])
    }
  })

  it('is a no-op for equal or out-of-range indices', async () => {
    const { reorderInColumn } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(reorderInColumn(placement, 1, 0, 0)).toBe(placement)
    expect(reorderInColumn(placement, 1, -1, 0)).toBe(placement)
    expect(reorderInColumn(placement, 1, 0, 99)).toBe(placement)
  })
})

describe('workspaceStore — setSize (pure reducer)', () => {
  it('clamps height to [MIN, MAX] for a grow-sizing panel', async () => {
    const { setSize, MIN, MAX } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(setSize(placement, 'panel-dom', 5000)['panel-dom'].size?.height).toBe(MAX)
    expect(setSize(placement, 'panel-dom', 1)['panel-dom'].size?.height).toBe(MIN)
  })

  it('is a no-op for a fixed-sizing panel', async () => {
    const { setSize } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const next = setSize(placement, 'panel-obdepth', 500)
    expect(next).toBe(placement)
    expect(next['panel-obdepth'].size).toBeUndefined()
  })

  it('ignores non-finite height', async () => {
    const { setSize } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(setSize(placement, 'panel-dom', NaN)).toBe(placement)
    expect(setSize(placement, 'panel-dom', Infinity)).toBe(placement)
  })
})

describe('workspaceStore — v1 -> v2 migration', () => {
  it('honors v1 col5 order and migrates cols 1-4 to registry defaults', async () => {
    const v1Col5 = ['panel-vp', 'panel-levels', 'panel-vwap']
    localStorage.setItem(STORAGE_KEY_V1, JSON.stringify({
      version: 1,
      order: v1Col5,
      sizes: { 'panel-vp': { height: 500 } },
    }))
    const useWorkspaceStore = await freshStore()
    const placement = useWorkspaceStore.getState().placement

    expect(placement['panel-vp'].order).toBe(0)
    expect(placement['panel-levels'].order).toBe(1)
    expect(placement['panel-vwap'].order).toBe(2)
    expect(placement['panel-vp'].size?.height).toBe(500)

    for (const p of PANEL_REGISTRY.filter((p) => p.defaultColumn !== 5)) {
      expect(placement[p.panelId].column).toBe(p.defaultColumn)
    }
    // v1 is left untouched.
    expect(localStorage.getItem(STORAGE_KEY_V1)).not.toBeNull()
  })

  // B4: `load()` used to eagerly `persist()` the v1->v2 migration result on
  // every import, which meant `fixed` mode (which never calls a mutator)
  // still wrote `rtb.workspace.v2` just by the module being imported. The
  // fix defers the write to the first actual mutator call.
  it('does NOT persist v2 on load alone (B4) — only once a mutator runs', async () => {
    localStorage.setItem(STORAGE_KEY_V1, JSON.stringify({
      version: 1,
      order: ['panel-vp'],
      sizes: {},
    }))
    const useWorkspaceStore = await freshStore()
    // Migrated placement is available in memory immediately...
    expect(useWorkspaceStore.getState().placement['panel-vp'].order).toBe(0)
    // ...but nothing was written to localStorage yet.
    expect(localStorage.getItem(STORAGE_KEY_V2)).toBeNull()

    // A mutator call (what dockable-mode drag handlers do) persists it.
    useWorkspaceStore.getState().persistNow()
    expect(localStorage.getItem(STORAGE_KEY_V2)).not.toBeNull()
  })

  it('v2-present state ignores v1 entirely', async () => {
    localStorage.setItem(STORAGE_KEY_V1, JSON.stringify({ version: 1, order: ['panel-vp'], sizes: {} }))
    localStorage.setItem(STORAGE_KEY_V2, JSON.stringify({
      version: 2,
      placement: { 'panel-vp': { column: 3, order: 0 } },
    }))
    const useWorkspaceStore = await freshStore()
    const placement = useWorkspaceStore.getState().placement
    expect(placement['panel-vp'].column).toBe(3)
  })
})

describe('workspaceStore — graceful degradation', () => {
  it('falls back to registry defaults on corrupt v2 JSON, without throwing', async () => {
    localStorage.setItem(STORAGE_KEY_V2, '{not json')
    const useWorkspaceStore = await freshStore()
    const placement = useWorkspaceStore.getState().placement
    expect(placement).toEqual(registryDefaultPlacement())
  })

  it('partial v2 (some panels missing) falls back those panels to registry defaults', async () => {
    localStorage.setItem(STORAGE_KEY_V2, JSON.stringify({
      version: 2,
      placement: { 'panel-dom': { column: 4, order: 0 } },
    }))
    const useWorkspaceStore = await freshStore()
    const placement = useWorkspaceStore.getState().placement
    expect(placement['panel-dom'].column).toBe(4)
    // panel-obdepth was absent from stored placement -> registry default.
    expect(placement['panel-obdepth'].column).toBe(2)
  })

  it('drops an unknown panelId present in stored placement', async () => {
    localStorage.setItem(STORAGE_KEY_V2, JSON.stringify({
      version: 2,
      placement: { 'panel-ghost': { column: 1, order: 0 } },
    }))
    const useWorkspaceStore = await freshStore()
    const placement = useWorkspaceStore.getState().placement
    expect(placement['panel-ghost']).toBeUndefined()
    for (const p of PANEL_REGISTRY) expect(placement[p.panelId]).toBeDefined()
  })

  // C5: a non-integer `column` value (e.g. `1.5`, a hand-edited or
  // corrupted localStorage blob) must fall back to the registry default,
  // same as an out-of-range integer.
  it('falls back to registry default column for a non-integer column value', async () => {
    localStorage.setItem(STORAGE_KEY_V2, JSON.stringify({
      version: 2,
      placement: { 'panel-dom': { column: 1.5, order: 0 } },
    }))
    const useWorkspaceStore = await freshStore()
    const placement = useWorkspaceStore.getState().placement
    expect(placement['panel-dom'].column).toBe(2)
  })

  // C5: two panels persisted with the SAME `order` in one column must not
  // collide/lose a panel — `normalizeColumns` re-sorts and re-normalizes to
  // a contiguous 0..n sequence (ties broken by registry `defaultOrder`),
  // so both panels stay present with distinct, contiguous order values.
  it('re-normalizes duplicate order values within a column to a contiguous, collision-free sequence', async () => {
    localStorage.setItem(STORAGE_KEY_V2, JSON.stringify({
      version: 2,
      placement: {
        'panel-dom': { column: 2, order: 0 },
        'panel-obdepth': { column: 2, order: 0 },
      },
    }))
    const useWorkspaceStore = await freshStore()
    const placement = useWorkspaceStore.getState().placement

    expect(placement['panel-dom']).toBeDefined()
    expect(placement['panel-obdepth']).toBeDefined()
    const col2Orders = [placement['panel-dom'].order, placement['panel-obdepth'].order].sort((a, b) => a - b)
    expect(col2Orders).toEqual([0, 1])
    expect(placement['panel-dom'].order).not.toBe(placement['panel-obdepth'].order)
  })

  // T-e fix (judgment-day round 3): a persisted `size.height` for a
  // `'fixed'`-sizing panel (e.g. `panel-obdepth`) used to survive the merge
  // regardless of `sizing` — it can never actually be applied (`setSize` is
  // a no-op for fixed panels), so it was dead/stale weight. Only
  // `'grow'`-sizing panels should keep a merged `size`.
  it('drops a persisted size for a fixed-sizing panel; keeps it for a grow-sizing panel (T-e)', async () => {
    localStorage.setItem(STORAGE_KEY_V2, JSON.stringify({
      version: 2,
      placement: {
        'panel-obdepth': { column: 2, order: 1, size: { height: 500 } }, // fixed-sizing
        'panel-dom': { column: 2, order: 0, size: { height: 500 } }, // grow-sizing
      },
    }))
    const useWorkspaceStore = await freshStore()
    const placement = useWorkspaceStore.getState().placement
    expect(placement['panel-obdepth'].size).toBeUndefined()
    expect(placement['panel-dom'].size?.height).toBe(500)
  })

  it('falls back to registry default column for an out-of-range/missing column value', async () => {
    localStorage.setItem(STORAGE_KEY_V2, JSON.stringify({
      version: 2,
      placement: { 'panel-dom': { column: 99, order: 0 }, 'panel-obdepth': { order: 0 } },
    }))
    const useWorkspaceStore = await freshStore()
    const placement = useWorkspaceStore.getState().placement
    expect(placement['panel-dom'].column).toBe(2)
    expect(placement['panel-obdepth'].column).toBe(2)
  })
})

describe('workspaceStore — isolation from colVisible / table visibility', () => {
  it('mutating placement never touches colVisible or column5.visibleTables keys', async () => {
    const useWorkspaceStore = await freshStore()
    localStorage.setItem('rtb.dashboard.colVisible.v1', JSON.stringify({ 1: true, 2: false, 3: true, 4: true, 5: true }))
    localStorage.setItem('rtb.column5.visibleTables.v2', JSON.stringify({ levels: true }))
    const before1 = localStorage.getItem('rtb.dashboard.colVisible.v1')
    const before2 = localStorage.getItem('rtb.column5.visibleTables.v2')

    useWorkspaceStore.getState().movePanel('panel-dom', 1, 0)
    useWorkspaceStore.getState().setSize('panel-dom', 400)
    useWorkspaceStore.getState().reset()

    expect(localStorage.getItem('rtb.dashboard.colVisible.v1')).toBe(before1)
    expect(localStorage.getItem('rtb.column5.visibleTables.v2')).toBe(before2)
  })
})

describe('workspaceStore — persistence across reload', () => {
  it('movePanel persists and reload picks it up', async () => {
    const useWorkspaceStore = await freshStore()
    useWorkspaceStore.getState().movePanel('panel-dom', 1, 0)

    const reloaded = await freshStore()
    expect(reloaded.getState().placement['panel-dom'].column).toBe(1)
  })

  it('setSize persists and reload picks it up', async () => {
    const useWorkspaceStore = await freshStore()
    useWorkspaceStore.getState().setSize('panel-dom', 400)

    const reloaded = await freshStore()
    expect(reloaded.getState().placement['panel-dom'].size?.height).toBe(400)
  })
})

describe('workspaceStore — reset', () => {
  it('restores registry defaults for all columns and clears the v2 key', async () => {
    const useWorkspaceStore = await freshStore()
    useWorkspaceStore.getState().movePanel('panel-dom', 1, 0)
    useWorkspaceStore.getState().setSize('panel-signals', 400)
    expect(localStorage.getItem(STORAGE_KEY_V2)).not.toBeNull()

    useWorkspaceStore.getState().reset()

    expect(localStorage.getItem(STORAGE_KEY_V2)).toBeNull()
    expect(useWorkspaceStore.getState().placement).toEqual(registryDefaultPlacement())
  })

  // B3: `reset()` used to remove ONLY `rtb.workspace.v2`. If a Stage 1
  // `rtb.workspace.v1` value was still present, the NEXT `load()` (a real
  // browser reload) fell through to the v1 migration branch and resurrected
  // the old order — "Restablecer diseño" silently undone across reload.
  it('is durable across reload even when a Stage 1 v1 value is present (B3)', async () => {
    localStorage.setItem(STORAGE_KEY_V1, JSON.stringify({
      version: 1,
      order: ['panel-vp', 'panel-levels'],
      sizes: {},
    }))
    const useWorkspaceStore = await freshStore()
    // Sanity: v1 IS honored on first load (pre-reset).
    expect(useWorkspaceStore.getState().placement['panel-vp'].order).toBe(0)

    useWorkspaceStore.getState().reset()
    expect(localStorage.getItem(STORAGE_KEY_V1)).toBeNull()
    expect(localStorage.getItem(STORAGE_KEY_V2)).toBeNull()

    // Simulate a reload: fresh module import, re-runs `load()`.
    const reloaded = await freshStore()
    expect(reloaded.getState().placement).toEqual(registryDefaultPlacement())
  })
})

describe('workspaceStore — B2: cross-column moves never lose a panel', () => {
  it('a column-1-4 panel dragged into column 5 has no registry `id` and is never gated by column-5 visibility', async () => {
    const { movePanel } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const next = movePanel(placement, 'panel-dom', 5, 0)
    expect(next['panel-dom'].column).toBe(5)
    // panel-dom has no `id` in PANEL_REGISTRY (col5-only field) — the
    // consuming component (`DockableColumn` in TradingPage.tsx) must treat
    // an `undefined` id as "always visible", never checking it against
    // `visibleTables`/`revealedIds`. This assertion documents the registry
    // invariant the render-layer fix (B2) relies on.
    const def = PANEL_REGISTRY.find((p) => p.panelId === 'panel-dom')
    expect(def?.id).toBeUndefined()
  })

  it('round-trip: col2 -> col5 -> back to col2 preserves the panel (never dropped from placement)', async () => {
    const { movePanel } = await import('./workspaceStore')
    let placement = registryDefaultPlacement()
    placement = movePanel(placement, 'panel-dom', 5, 0)
    expect(placement['panel-dom']).toBeDefined()
    expect(placement['panel-dom'].column).toBe(5)

    placement = movePanel(placement, 'panel-dom', 2, 0)
    expect(placement['panel-dom']).toBeDefined()
    expect(placement['panel-dom'].column).toBe(2)
  })

  it('a col5-native panel dragged into column 1 stays in placement and reachable', async () => {
    const { movePanel } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const next = movePanel(placement, 'panel-levels', 1, 0)
    expect(next['panel-levels'].column).toBe(1)
    expect(next['panel-levels']).toBeDefined()
  })
})

describe('workspaceStore — persist() swallows a localStorage throw', () => {
  it('setSize does not throw even if localStorage.setItem throws', async () => {
    const useWorkspaceStore = await freshStore()
    const spy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota exceeded')
    })
    try {
      expect(() => useWorkspaceStore.getState().setSize('panel-dom', 400)).not.toThrow()
    } finally {
      spy.mockRestore()
    }
  })
})

describe('workspaceStore — orderedPanelIds (pure helper)', () => {
  it('returns ids sorted by order for the requested column', async () => {
    const { orderedPanelIds } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const col4Ids = orderedPanelIds(placement, undefined, 4)
    expect(col4Ids).toEqual(['panel-signals', 'panel-volume', 'panel-trades'])
  })

  it('returns [] for a column gated invisible by colVisible', async () => {
    const { orderedPanelIds } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(orderedPanelIds(placement, { 4: false }, 4)).toEqual([])
  })
})

describe('workspaceStore — resolveDragMove (H1/H2 pure target resolution)', () => {
  it('over a sibling panel in the SAME column resolves a same-column reorder', async () => {
    const { resolveDragMove, reorderInColumn, orderedPanelIds } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const res = resolveDragMove(placement, undefined, 'panel-signals', 'panel-trades')
    // T-b regression fix: `toIndex` is in POST-removal coordinates (see
    // `reorderInColumn`'s splice-then-splice semantics) — dropping
    // `panel-signals` (index 0) on `panel-trades` (index 2), upper half,
    // must land it immediately BEFORE `panel-trades` in the final order.
    expect(res).toEqual({ sourceColumn: 4, targetColumn: 4, sameColumn: true, fromIndex: 0, toIndex: 1 })
    const next = reorderInColumn(placement, res!.targetColumn, res!.fromIndex, res!.toIndex)
    expect(orderedPanelIds(next, undefined, 4)).toEqual(['panel-volume', 'panel-signals', 'panel-trades'])
  })

  it('over a panel in a DIFFERENT column resolves a cross-column move at that panel\'s index', async () => {
    const { resolveDragMove } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const res = resolveDragMove(placement, undefined, 'panel-dom', 'panel-signals')
    expect(res).toEqual({ sourceColumn: 2, targetColumn: 4, sameColumn: false, fromIndex: -1, toIndex: 0 })
  })

  it('over the column\'s OWN droppable (col-N) resolves to "end of that column" — H1 fix', async () => {
    const { resolveDragMove } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()

    // Cross-column: dropping panel-dom directly on column 4's container ->
    // append after its existing 3 panels.
    const cross = resolveDragMove(placement, undefined, 'panel-dom', 'col-4')
    expect(cross).toEqual({ sourceColumn: 2, targetColumn: 4, sameColumn: false, fromIndex: -1, toIndex: 3 })

    // Same-column: dropping panel-signals on its OWN column's container ->
    // moves to the last index of that column's full list.
    const same = resolveDragMove(placement, undefined, 'panel-signals', 'col-4')
    expect(same).toEqual({ sourceColumn: 4, targetColumn: 4, sameColumn: true, fromIndex: 0, toIndex: 2 })
  })

  it('dropping onto an EMPTY column resolves toIndex 0', async () => {
    const { resolveDragMove } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    // Empty out column 3 by reassigning all of its panels elsewhere.
    const emptied = {
      ...placement,
      'panel-footprint-live': { column: 1, order: 10 },
      'panel-passive-levels': { column: 1, order: 11 },
      'panel-liquidity-heatmap': { column: 1, order: 12 },
    }
    const res = resolveDragMove(emptied, undefined, 'panel-dom', 'col-3')
    expect(res).toEqual({ sourceColumn: 2, targetColumn: 3, sameColumn: false, fromIndex: -1, toIndex: 0 })
  })

  it('is a no-op (null) for a self-drop (active === over)', async () => {
    const { resolveDragMove } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(resolveDragMove(placement, undefined, 'panel-dom', 'panel-dom')).toBeNull()
  })

  it('is a no-op (null) for an unknown active panel', async () => {
    const { resolveDragMove } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(resolveDragMove(placement, undefined, 'panel-ghost', 'panel-dom')).toBeNull()
  })

  it('is a no-op (null) for an unresolvable over id', async () => {
    const { resolveDragMove } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(resolveDragMove(placement, undefined, 'panel-dom', 'panel-ghost')).toBeNull()
  })

  // T-d fix (judgment-day round 3) supersedes this scenario's original
  // expectation: a colVisible-hidden target column used to still resolve an
  // (empty-list) index — now `resolveDragMove` rejects the move outright
  // (see the T-d test below), which is the correct behavior a hidden column
  // should have had from the start.
  it('rejects (does not silently resolve) a move targeting a colVisible-hidden column', async () => {
    const { resolveDragMove } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const res = resolveDragMove(placement, { 4: false }, 'panel-dom', 'col-4')
    expect(res).toBeNull()
  })

  // T-d fix (judgment-day round 3): a hidden target column (colVisible[col]
  // === false — whether gated by a `colVisible` preset or, via
  // `TradingPage.tsx`'s `focusScopedColVisible`, by focus mode) must reject
  // the move entirely, not just resolve an empty sibling list for it.
  it('T-d: rejects (null) a move targeting a colVisible-hidden column via a sibling-panel over id (not just col-N)', async () => {
    const { resolveDragMove } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(resolveDragMove(placement, { 4: false }, 'panel-dom', 'panel-signals')).toBeNull()
  })

  // T-b fix: dropping ON a sibling panel used to always insert BEFORE it —
  // `isBelow` (5th param) lets a drop on the panel's lower half insert AFTER.
  it('T-b: isBelow inserts AFTER the over panel instead of before it', async () => {
    const { resolveDragMove } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()

    const before = resolveDragMove(placement, undefined, 'panel-signals', 'panel-trades')
    // T-b regression fix: post-removal coordinates (see `reorderInColumn`) —
    // NOT `panel-trades`' own PRE-removal index (2) anymore.
    expect(before?.toIndex).toBe(1)

    const after = resolveDragMove(placement, undefined, 'panel-signals', 'panel-trades', true)
    expect(after?.toIndex).toBe(2)
  })

  // T-b REGRESSION fix (judgment-day round 3 re-review): the tests above only
  // assert the raw `toIndex` resolveDragMove returns — that enshrined the
  // broken same-column FORWARD reorder, because `toIndex` was never actually
  // APPLIED through `reorderInColumn`'s real splice-then-splice semantics.
  // These cases apply the resolved action through the real reducer and
  // assert the FINAL panel order, which is the actual consumer contract.
  describe('T-b regression: end-to-end final order through reorderInColumn/movePanel', () => {
    it('forward + upper half: panel-signals dropped on panel-trades\' UPPER half lands BEFORE it', async () => {
      const { resolveDragMove, reorderInColumn, orderedPanelIds } = await import('./workspaceStore')
      const placement = registryDefaultPlacement()
      const res = resolveDragMove(placement, undefined, 'panel-signals', 'panel-trades', false)
      const next = reorderInColumn(placement, res!.targetColumn, res!.fromIndex, res!.toIndex)
      expect(orderedPanelIds(next, undefined, 4)).toEqual(['panel-volume', 'panel-signals', 'panel-trades'])
    })

    it('forward + lower half onto the LAST panel: panel-signals dropped on panel-trades\' LOWER half must actually MOVE (was a silent no-op)', async () => {
      const { resolveDragMove, reorderInColumn, orderedPanelIds } = await import('./workspaceStore')
      const placement = registryDefaultPlacement()
      const res = resolveDragMove(placement, undefined, 'panel-signals', 'panel-trades', true)
      const next = reorderInColumn(placement, res!.targetColumn, res!.fromIndex, res!.toIndex)
      expect(orderedPanelIds(next, undefined, 4)).toEqual(['panel-volume', 'panel-trades', 'panel-signals'])
    })

    it('backward + upper half: panel-trades dropped on panel-signals\' UPPER half lands BEFORE it', async () => {
      const { resolveDragMove, reorderInColumn, orderedPanelIds } = await import('./workspaceStore')
      const placement = registryDefaultPlacement()
      const res = resolveDragMove(placement, undefined, 'panel-trades', 'panel-signals', false)
      const next = reorderInColumn(placement, res!.targetColumn, res!.fromIndex, res!.toIndex)
      expect(orderedPanelIds(next, undefined, 4)).toEqual(['panel-trades', 'panel-signals', 'panel-volume'])
    })

    it('backward + lower half: panel-trades dropped on panel-signals\' LOWER half lands immediately AFTER it', async () => {
      const { resolveDragMove, reorderInColumn, orderedPanelIds } = await import('./workspaceStore')
      const placement = registryDefaultPlacement()
      const res = resolveDragMove(placement, undefined, 'panel-trades', 'panel-signals', true)
      const next = reorderInColumn(placement, res!.targetColumn, res!.fromIndex, res!.toIndex)
      expect(orderedPanelIds(next, undefined, 4)).toEqual(['panel-signals', 'panel-trades', 'panel-volume'])
    })

    it('cross-column + lower half: panel-dom (col 2) dropped on panel-signals\' (col 4) LOWER half lands immediately AFTER it — unaffected by the same-column fix', async () => {
      const { resolveDragMove, movePanel, orderedPanelIds } = await import('./workspaceStore')
      const placement = registryDefaultPlacement()
      const res = resolveDragMove(placement, undefined, 'panel-dom', 'panel-signals', true)
      expect(res!.sameColumn).toBe(false)
      const next = movePanel(placement, 'panel-dom', res!.targetColumn, res!.toIndex)
      expect(orderedPanelIds(next, undefined, 4)).toEqual(['panel-signals', 'panel-dom', 'panel-volume', 'panel-trades'])
    })
  })
})

describe('workspaceStore — resolveDragEndAction (C1: extracted core of handleDragEnd)', () => {
  it('over a sibling panel in the SAME column resolves a "reorder" action', async () => {
    const { resolveDragEndAction, reorderInColumn, orderedPanelIds } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const action = resolveDragEndAction(placement, undefined, 'panel-signals', 'panel-trades')
    // T-b regression fix: post-removal coordinates — verify via the actual
    // final order, not just the raw resolved index.
    expect(action).toEqual({ type: 'reorder', column: 4, fromIndex: 0, toIndex: 1 })
    const next = reorderInColumn(placement, (action as { column: number }).column, (action as { fromIndex: number }).fromIndex, (action as { toIndex: number }).toIndex)
    expect(orderedPanelIds(next, undefined, 4)).toEqual(['panel-volume', 'panel-signals', 'panel-trades'])
  })

  it('over the column\'s OWN droppable (col-N) resolves a "reorder"/"move" to the end of that column', async () => {
    const { resolveDragEndAction } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()

    const cross = resolveDragEndAction(placement, undefined, 'panel-dom', 'col-4')
    expect(cross).toEqual({ type: 'move', panelId: 'panel-dom', column: 4, index: 3 })

    const same = resolveDragEndAction(placement, undefined, 'panel-signals', 'col-4')
    expect(same).toEqual({ type: 'reorder', column: 4, fromIndex: 0, toIndex: 2 })
  })

  it('over a panel in a DIFFERENT column resolves a "move" action', async () => {
    const { resolveDragEndAction } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    const action = resolveDragEndAction(placement, undefined, 'panel-dom', 'panel-signals')
    expect(action).toEqual({ type: 'move', panelId: 'panel-dom', column: 4, index: 0 })
  })

  it('is a no-op (null) for a self-drop (active === over)', async () => {
    const { resolveDragEndAction } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(resolveDragEndAction(placement, undefined, 'panel-dom', 'panel-dom')).toBeNull()
  })

  // I2: `over === null` (out-of-bounds cancel from the collision strategy, or
  // any other case where dnd-kit resolves no collision at all) must be a
  // no-op — this is the drag-end-side half of the out-of-bounds-cancel fix.
  it('is a no-op (null) when overId is null (I2 out-of-bounds cancel)', async () => {
    const { resolveDragEndAction } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(resolveDragEndAction(placement, undefined, 'panel-dom', null)).toBeNull()
  })

  it('is a no-op (null) for an unresolvable over id', async () => {
    const { resolveDragEndAction } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(resolveDragEndAction(placement, undefined, 'panel-dom', 'panel-ghost')).toBeNull()
  })

  it('is a no-op (null) for an unknown active panel', async () => {
    const { resolveDragEndAction } = await import('./workspaceStore')
    const placement = registryDefaultPlacement()
    expect(resolveDragEndAction(placement, undefined, 'panel-ghost', 'panel-dom')).toBeNull()
  })
})

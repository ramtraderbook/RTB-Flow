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
    // Migration result is persisted as v2.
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
})

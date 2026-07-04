/**
 * Tests for workspaceStore.ts — persist/merge/clamp/reset/corrupt-degradation
 * and the pure `reorderArray` reducer.
 *
 * The store reads `localStorage` and `PANEL_REGISTRY` at module-load time
 * (`create<WorkspaceState>()(...)` runs `load()` once), so each scenario that
 * needs a specific `localStorage` state resets modules via `vi.resetModules()`
 * and re-imports the store fresh — mirroring how `uiStore` boots on page load.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { PANEL_REGISTRY, defaultOrder } from '../config/panelRegistry'

const STORAGE_KEY = 'rtb.workspace.v1'

async function freshStore() {
  vi.resetModules()
  const mod = await import('./workspaceStore')
  return mod.default
}

beforeEach(() => {
  localStorage.clear()
})

afterEach(() => {
  localStorage.clear()
})

describe('workspaceStore — reorderArray (pure reducer)', () => {
  it('moves an element and preserves all others', async () => {
    const { reorderArray } = await import('./workspaceStore')
    const order = ['a', 'b', 'c', 'd']
    expect(reorderArray(order, 3, 0)).toEqual(['d', 'a', 'b', 'c'])
    expect(reorderArray(order, 0, 2)).toEqual(['b', 'c', 'a', 'd'])
    // Original array is untouched (pure).
    expect(order).toEqual(['a', 'b', 'c', 'd'])
  })

  it('is a no-op for equal or out-of-range indices', async () => {
    const { reorderArray } = await import('./workspaceStore')
    const order = ['a', 'b', 'c']
    expect(reorderArray(order, 1, 1)).toEqual(['a', 'b', 'c'])
    expect(reorderArray(order, -1, 1)).toEqual(['a', 'b', 'c'])
    expect(reorderArray(order, 0, 5)).toEqual(['a', 'b', 'c'])
  })
})

describe('workspaceStore — reorderVisibleWithinFull (pure, F5)', () => {
  it('drags a visible panel past another over a hidden panel, keeping the hidden slot', async () => {
    const { reorderVisibleWithinFull } = await import('./workspaceStore')
    const fullOrder = ['A', 'hidden', 'B']
    const visibleIds = ['A', 'B']
    const next = reorderVisibleWithinFull(fullOrder, visibleIds, 'A', 'B')
    expect(next).toEqual(['B', 'hidden', 'A'])
    // Hidden panel keeps its absolute slot (index 1).
    expect(next.indexOf('hidden')).toBe(1)
  })

  it('swaps two adjacent visible panels with no hidden panel in the mix', async () => {
    const { reorderVisibleWithinFull } = await import('./workspaceStore')
    const fullOrder = ['A', 'B', 'C']
    const visibleIds = ['A', 'B', 'C']
    expect(reorderVisibleWithinFull(fullOrder, visibleIds, 'A', 'B')).toEqual(['B', 'A', 'C'])
  })

  it('is a no-op when activeId === overId', async () => {
    const { reorderVisibleWithinFull } = await import('./workspaceStore')
    const fullOrder = ['A', 'hidden', 'B']
    const visibleIds = ['A', 'B']
    const next = reorderVisibleWithinFull(fullOrder, visibleIds, 'A', 'A')
    expect(next).toBe(fullOrder)
  })

  it('returns the input unchanged when activeId or overId is unknown', async () => {
    const { reorderVisibleWithinFull } = await import('./workspaceStore')
    const fullOrder = ['A', 'hidden', 'B']
    const visibleIds = ['A', 'B']
    expect(reorderVisibleWithinFull(fullOrder, visibleIds, 'ghost', 'B')).toBe(fullOrder)
    expect(reorderVisibleWithinFull(fullOrder, visibleIds, 'A', 'ghost')).toBe(fullOrder)
  })

  it('never drops or duplicates an id, regardless of hidden panel positions', async () => {
    const { reorderVisibleWithinFull } = await import('./workspaceStore')
    const fullOrder = ['A', 'hidden1', 'B', 'hidden2', 'C']
    const visibleIds = ['A', 'B', 'C']
    const next = reorderVisibleWithinFull(fullOrder, visibleIds, 'C', 'A')
    expect(next).toHaveLength(fullOrder.length)
    expect(new Set(next)).toEqual(new Set(fullOrder))
  })
})

describe('workspaceStore — default load', () => {
  it('produces order = defaultOrder() and sizes = {} when the key is absent', async () => {
    const useWorkspaceStore = await freshStore()
    const state = useWorkspaceStore.getState()
    expect(state.order).toEqual(defaultOrder())
    expect(state.sizes).toEqual({})
  })
})

describe('workspaceStore — graceful degradation', () => {
  it('falls back to defaults on corrupt JSON, without throwing', async () => {
    localStorage.setItem(STORAGE_KEY, '{not json')
    const useWorkspaceStore = await freshStore()
    const state = useWorkspaceStore.getState()
    expect(state.order).toEqual(defaultOrder())
    expect(state.sizes).toEqual({})
  })

  it('drops an unknown panel ID present in stored order/sizes', async () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      version: 1,
      order: ['panel-ghost', ...defaultOrder()],
      sizes: { 'panel-ghost': { height: 300 } },
    }))
    const useWorkspaceStore = await freshStore()
    const state = useWorkspaceStore.getState()
    expect(state.order).not.toContain('panel-ghost')
    expect(state.sizes['panel-ghost']).toBeUndefined()
    // All registered panels still present.
    for (const t of PANEL_REGISTRY) expect(state.order).toContain(t.panelId)
  })

  it('dedupes a stored order containing a duplicated id (F3)', async () => {
    const [first, ...rest] = defaultOrder()
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      version: 1,
      order: [first, ...rest, first], // `first` duplicated
      sizes: {},
    }))
    const useWorkspaceStore = await freshStore()
    const state = useWorkspaceStore.getState()
    // No duplicate ids in the loaded order.
    expect(new Set(state.order).size).toBe(state.order.length)
    // Still all registry panels present exactly once.
    expect(state.order).toEqual(defaultOrder())
  })

  it('appends a registry panel missing from stored order with default size', async () => {
    const [first, ...rest] = defaultOrder()
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      version: 1,
      order: rest, // `first` intentionally missing — simulates a newly added panel
      sizes: {},
    }))
    const useWorkspaceStore = await freshStore()
    const state = useWorkspaceStore.getState()
    expect(state.order).toContain(first)
    expect(state.order[state.order.length - 1]).toBe(first)
    expect(state.sizes[first]).toBeUndefined()
  })
})

describe('workspaceStore — setSize clamp', () => {
  it('clamps a height above MAX down to MAX', async () => {
    const useWorkspaceStore = await freshStore()
    const { MAX } = await import('./workspaceStore')
    const panelId = defaultOrder()[0]
    useWorkspaceStore.getState().setSize(panelId, 5000)
    expect(useWorkspaceStore.getState().sizes[panelId]?.height).toBe(MAX)
  })

  it('clamps a height below MIN up to MIN', async () => {
    const useWorkspaceStore = await freshStore()
    const { MIN } = await import('./workspaceStore')
    const panelId = defaultOrder()[0]
    useWorkspaceStore.getState().setSize(panelId, 1)
    expect(useWorkspaceStore.getState().sizes[panelId]?.height).toBe(MIN)
  })

  it('ignores non-finite height input (NaN/Infinity)', async () => {
    const useWorkspaceStore = await freshStore()
    const panelId = defaultOrder()[0]
    useWorkspaceStore.getState().setSize(panelId, NaN)
    expect(useWorkspaceStore.getState().sizes[panelId]).toBeUndefined()
    useWorkspaceStore.getState().setSize(panelId, Infinity)
    expect(useWorkspaceStore.getState().sizes[panelId]).toBeUndefined()
  })
})

describe('workspaceStore — persistence across reload', () => {
  it('reorder persists the new order and reload picks it up', async () => {
    const useWorkspaceStore = await freshStore()
    const newOrder = [...defaultOrder()].reverse()
    useWorkspaceStore.getState().reorder(newOrder)

    const reloaded = await freshStore()
    expect(reloaded.getState().order).toEqual(newOrder)
  })

  it('setSize persists to localStorage and reload picks it up', async () => {
    const useWorkspaceStore = await freshStore()
    const panelId = defaultOrder()[0]
    useWorkspaceStore.getState().setSize(panelId, 400)

    const reloaded = await freshStore()
    expect(reloaded.getState().sizes[panelId]?.height).toBe(400)
  })
})

describe('workspaceStore — reset', () => {
  it('clears localStorage and restores order/sizes to registry defaults', async () => {
    const useWorkspaceStore = await freshStore()
    const panelId = defaultOrder()[0]
    useWorkspaceStore.getState().reorder([...defaultOrder()].reverse())
    useWorkspaceStore.getState().setSize(panelId, 400)
    expect(localStorage.getItem(STORAGE_KEY)).not.toBeNull()

    useWorkspaceStore.getState().reset()

    expect(localStorage.getItem(STORAGE_KEY)).toBeNull()
    const state = useWorkspaceStore.getState()
    expect(state.order).toEqual(defaultOrder())
    expect(state.sizes).toEqual({})
  })
})

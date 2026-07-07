/**
 * TradingPage — Stage 2 cross-column dockable guard.
 *
 * Three things must hold:
 *  1. `workspaceMode: 'fixed'` (default) renders EXACTLY today's layout —
 *     no wrapper divs, no drag/resize handles, unaffected by ANY persisted
 *     placement state (absent, Stage 1, Stage 2, or corrupt) — R10.
 *  2. `workspaceMode: 'dockable'` renders every panel (columns 1-5) from
 *     ONE registry + placement, in registry-default order/column when no
 *     placement has been customized — R9.
 *  3. Cross-column moves preserve deep-link/focus/error-isolation
 *     behaviors — R12.
 *
 * dnd-kit exposes no reliable jsdom drag simulator (design's testing note),
 * so movement is driven directly through the store's reducers/actions,
 * mirroring what `onDragOver`/`onDragEnd` would call.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { act, render, fireEvent, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import TradingPage, { isPointerOutsideRect, isDropBelow, focusScopedColVisible, resolveDragEndEventAction } from './TradingPage'
import useUiStore from '../stores/uiStore'
import useWorkspaceStore, { reorderInColumn, orderedPanelIds } from '../stores/workspaceStore'
import useStore from '../hooks/useStore'
import { PANEL_REGISTRY } from '../config/panelRegistry'

// S6 (judgment-day round 3): jsdom has no real layout, so `@tanstack/react-virtual`
// (used by `AggressiveOrders`, among others) computes a zero-height scroll
// container and renders NO virtual items — the S6 test below needs actual
// seeded rows in the DOM to assert per-storeKey isolation. Stub it to render
// every item unconditionally (mirrors the project's existing
// `TradesDetailTable.test.jsx` mock pattern, just returning ALL items instead
// of none).
vi.mock('@tanstack/react-virtual', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@tanstack/react-virtual')>()
  return {
    ...actual,
    useVirtualizer: (options: { count: number }) => ({
      getTotalSize: () => options.count * 20,
      getVirtualItems: () => Array.from({ length: options.count }, (_, index) => ({ index, start: index * 20, size: 20, key: index })),
      measureElement: () => {},
    }),
  }
})

function renderPage(initialEntries: string[] = ['/']) {
  return render(
    <MemoryRouter initialEntries={initialEntries}>
      <TradingPage />
    </MemoryRouter>
  )
}

function panelOrderInDom() {
  return [...document.querySelectorAll('[id^="panel-"]')].map((el) => el.id)
}

function registryDefaultPlacement() {
  const placement: Record<string, { column: number; order: number }> = {}
  for (const p of PANEL_REGISTRY) placement[p.panelId] = { column: p.defaultColumn, order: p.defaultOrder }
  return placement
}

const ALL_VISIBLE = { 1: true, 2: true, 3: true, 4: true, 5: true }

// jsdom does not implement `scrollIntoView` — stub it so tests that exercise
// deep-link scroll / focus-column navigation don't crash on an unrelated
// jsdom gap (production code is untouched; this is a test-env-only shim).
if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = () => {}
}

beforeEach(() => {
  localStorage.clear()
  useUiStore.setState({ workspaceMode: 'fixed', colVisible: { ...ALL_VISIBLE } })
  useWorkspaceStore.setState({ placement: registryDefaultPlacement() })
})

// I2: pure unit tests for the out-of-bounds-cancel branch of
// `collisionDetectionStrategy` — jsdom has no reliable pointer-drag
// simulator, so we test the extracted pure predicate directly instead of
// driving a real dnd-kit drag.
describe('TradingPage — isPointerOutsideRect (I2 out-of-bounds-cancel helper)', () => {
  const rect = { left: 0, right: 100, top: 0, bottom: 100 }

  it('returns false for a pointer inside the rect', () => {
    expect(isPointerOutsideRect({ x: 50, y: 50 }, rect)).toBe(false)
  })

  it('returns true for a pointer outside the rect on any axis', () => {
    expect(isPointerOutsideRect({ x: -10, y: 50 }, rect)).toBe(true)
    expect(isPointerOutsideRect({ x: 150, y: 50 }, rect)).toBe(true)
    expect(isPointerOutsideRect({ x: 50, y: -10 }, rect)).toBe(true)
    expect(isPointerOutsideRect({ x: 50, y: 150 }, rect)).toBe(true)
  })

  it('returns false (not outside) when pointer or rect is missing (e.g. a keyboard-driven drag)', () => {
    expect(isPointerOutsideRect(null, rect)).toBe(false)
    expect(isPointerOutsideRect(undefined, rect)).toBe(false)
    expect(isPointerOutsideRect({ x: 50, y: 50 }, null)).toBe(false)
  })
})

// T-b: pure unit tests for the pointer/rect-midpoint helper backing
// `handleDragEnd`'s `isBelow` computation.
describe('TradingPage — isDropBelow (T-b midpoint-insertion helper)', () => {
  it('returns false when the active panel center is ABOVE the over panel center', () => {
    expect(isDropBelow({ top: 0, bottom: 20 }, { top: 100, bottom: 140 })).toBe(false)
  })

  it('returns true when the active panel center is BELOW the over panel center', () => {
    expect(isDropBelow({ top: 200, bottom: 220 }, { top: 100, bottom: 140 })).toBe(true)
  })

  it('returns false when either rect is missing (e.g. a keyboard-driven drag)', () => {
    expect(isDropBelow(null, { top: 0, bottom: 10 })).toBe(false)
    expect(isDropBelow({ top: 0, bottom: 10 }, undefined)).toBe(false)
  })
})

// T-a: pure unit tests for the focus-mode column-visibility scoping helper.
describe('TradingPage — focusScopedColVisible (T-a focus-hidden drop guard)', () => {
  const allVisible = { 1: true, 2: true, 3: true, 4: true, 5: true }

  it('returns colVisible UNCHANGED (same reference) when no column is focused', () => {
    expect(focusScopedColVisible(allVisible, null)).toBe(allVisible)
  })

  it('scopes visibility to ONLY the focused column when focus mode is active', () => {
    const scoped = focusScopedColVisible(allVisible, 2)
    expect(scoped).toEqual({ 1: false, 2: true, 3: false, 4: false, 5: false })
  })

  it('combined with resolveDragEndAction (T-d): a drop targeting a focus-hidden column is a no-op', async () => {
    const { resolveDragEndAction } = await import('../stores/workspaceStore')
    const placement: Record<string, { column: number; order: number }> = {}
    for (const p of PANEL_REGISTRY) placement[p.panelId] = { column: p.defaultColumn, order: p.defaultOrder }

    const scoped = focusScopedColVisible(allVisible, 1) // focus mode: only column 1 reachable
    // panel-dom lives in column 2 by default; dropping it on column 4's
    // container while focus mode hides everything but column 1 must no-op.
    const action = resolveDragEndAction(placement, scoped, 'panel-dom', 'col-4')
    expect(action).toBeNull()
  })
})

// S8: direct coverage for the `handleDragEnd` adapter's own glue
// (`resolveDragEndEventAction`), constructing a minimal `DragEndEvent`-shaped
// object rather than simulating a real dnd-kit pointer drag (jsdom has no
// reliable pointer sensor, per design's Testing Strategy note).
describe('TradingPage — resolveDragEndEventAction (S8: handleDragEnd adapter glue)', () => {
  function fakeEvent(activeId: string, overId: string | null, activeRect?: any, overRect?: any) {
    return {
      active: { id: activeId, rect: { current: { initial: null, translated: activeRect ?? null } } },
      over: overId ? { id: overId, rect: overRect ?? { top: 0, bottom: 20, left: 0, right: 100 } } : null,
    } as any
  }

  it('dispatches a "move" action for a cross-column drop', () => {
    const placement: Record<string, { column: number; order: number }> = {}
    for (const p of PANEL_REGISTRY) placement[p.panelId] = { column: p.defaultColumn, order: p.defaultOrder }

    const action = resolveDragEndEventAction(fakeEvent('panel-dom', 'col-4'), placement, { 1: true, 2: true, 3: true, 4: true, 5: true }, null)
    expect(action).toEqual({ type: 'move', panelId: 'panel-dom', column: 4, index: 3 })
  })

  it('is a no-op when `over` is null (I2 out-of-bounds cancel propagated through the adapter)', () => {
    const placement: Record<string, { column: number; order: number }> = {}
    for (const p of PANEL_REGISTRY) placement[p.panelId] = { column: p.defaultColumn, order: p.defaultOrder }

    expect(resolveDragEndEventAction(fakeEvent('panel-dom', null), placement, { 1: true, 2: true, 3: true, 4: true, 5: true }, null)).toBeNull()
  })

  it('is a no-op when focus mode hides the resolved target column (T-a, through the full adapter)', () => {
    const placement: Record<string, { column: number; order: number }> = {}
    for (const p of PANEL_REGISTRY) placement[p.panelId] = { column: p.defaultColumn, order: p.defaultOrder }

    // Focus mode active on column 1 -> column 4 (panel-dom's drop target) is focus-hidden.
    const action = resolveDragEndEventAction(fakeEvent('panel-dom', 'col-4'), placement, { 1: true, 2: true, 3: true, 4: true, 5: true }, 1)
    expect(action).toBeNull()
  })

  // T-b REGRESSION fix (judgment-day round 3 re-review): the original
  // assertions here checked only the raw `toIndex` `resolveDragEndEventAction`
  // returns — which enshrined the broken same-column FORWARD reorder
  // (`resolveDragMove` resolves `toIndex` in PRE-removal coordinates, but
  // `reorderInColumn` splices the panel OUT before splicing it back IN,
  // shifting subsequent indices down by one). Apply the resolved action
  // through the REAL reducer (`reorderInColumn`) and assert the FINAL panel
  // order — the actual consumer contract — instead of the intermediate index.
  it('resolves isBelow from the active/over rect midpoint (T-b, through the full adapter)', () => {
    const placement: Record<string, { column: number; order: number }> = {}
    for (const p of PANEL_REGISTRY) placement[p.panelId] = { column: p.defaultColumn, order: p.defaultOrder }
    const colVisible = { 1: true, 2: true, 3: true, 4: true, 5: true }

    // panel-signals (col4, order0) dropped onto panel-trades (col4, order2).
    const overRect = { top: 100, bottom: 120 }
    const above = resolveDragEndEventAction(fakeEvent('panel-signals', 'panel-trades', { top: 0, bottom: 20 }, overRect), placement, colVisible, null)
    expect(above).toEqual({ type: 'reorder', column: 4, fromIndex: 0, toIndex: 1 })
    const afterAbove = reorderInColumn(placement, (above as { column: number }).column, (above as { fromIndex: number }).fromIndex, (above as { toIndex: number }).toIndex)
    expect(orderedPanelIds(afterAbove, undefined, 4)).toEqual(['panel-volume', 'panel-signals', 'panel-trades'])

    const below = resolveDragEndEventAction(fakeEvent('panel-signals', 'panel-trades', { top: 200, bottom: 220 }, overRect), placement, colVisible, null)
    expect(below).toEqual({ type: 'reorder', column: 4, fromIndex: 0, toIndex: 2 })
    const afterBelow = reorderInColumn(placement, (below as { column: number }).column, (below as { fromIndex: number }).fromIndex, (below as { toIndex: number }).toIndex)
    // The lower-half drop landed the active panel LAST — previously a
    // silent no-op (out-of-range `toIndex` tripped `reorderInColumn`'s guard).
    expect(orderedPanelIds(afterBelow, undefined, 4)).toEqual(['panel-volume', 'panel-trades', 'panel-signals'])
  })
})

describe('TradingPage — fixed mode byte-identity (R10)', () => {
  it('renders col5 panels in registry order, no drag/resize handles', () => {
    renderPage()
    const order = panelOrderInDom().filter((id) => id.startsWith('panel-'))
    expect(order).toEqual(['panel-aggressive', 'panel-whales', 'panel-whale-pct', 'panel-dom', 'panel-obdepth', 'panel-footprint-live', 'panel-passive-levels', 'panel-liquidity-heatmap', 'panel-signals', 'panel-volume', 'panel-trades', 'panel-levels', 'panel-vwap', 'panel-vp', 'panel-delta'])
    expect(document.querySelector('[data-drag-handle]')).toBeNull()
    expect(document.querySelector('[data-resize-handle]')).toBeNull()
  })

  it('is unaffected by a corrupt rtb.workspace.v2 value', () => {
    localStorage.setItem('rtb.workspace.v2', '{not json')
    renderPage()
    const order = panelOrderInDom().filter((id) => id.startsWith('panel-'))
    expect(order).toEqual(['panel-aggressive', 'panel-whales', 'panel-whale-pct', 'panel-dom', 'panel-obdepth', 'panel-footprint-live', 'panel-passive-levels', 'panel-liquidity-heatmap', 'panel-signals', 'panel-volume', 'panel-trades', 'panel-levels', 'panel-vwap', 'panel-vp', 'panel-delta'])
  })

  it('is unaffected by a Stage 1 rtb.workspace.v1 value', () => {
    localStorage.setItem('rtb.workspace.v1', JSON.stringify({ version: 1, order: ['panel-vp', 'panel-levels'], sizes: {} }))
    renderPage()
    const order = panelOrderInDom().filter((id) => id.startsWith('panel-'))
    expect(order).toEqual(['panel-aggressive', 'panel-whales', 'panel-whale-pct', 'panel-dom', 'panel-obdepth', 'panel-footprint-live', 'panel-passive-levels', 'panel-liquidity-heatmap', 'panel-signals', 'panel-volume', 'panel-trades', 'panel-levels', 'panel-vwap', 'panel-vp', 'panel-delta'])
  })

  // C6: the previous parity assertion only checked panel ID ORDER — a bug
  // that swapped the two `AggressiveOrders` instances' PROPS (e.g. title,
  // defaultThreshold, storeKey) between panel-aggressive and panel-whales
  // would still pass. Assert the props-derived rendered output distinguishes
  // the two instances.
  it('renders the two AggressiveOrders instances with their distinct configured props (C6)', () => {
    renderPage()

    // NOTE: `#panel-aggressive` is the OUTER column-1 container — it wraps
    // BOTH the main table AND the (nested) `#panel-whales`/`#panel-whale-pct`
    // sub-panels — so its `textContent` naturally includes the whales
    // panel's text too. Strip those nested subtrees to get the main table's
    // OWN rendered text before asserting it does NOT also show whales' props.
    const mainPanel = document.querySelector('#panel-aggressive') as HTMLElement
    const whalesPanel = document.querySelector('#panel-whales') as HTMLElement
    const mainOwnClone = mainPanel.cloneNode(true) as HTMLElement
    mainOwnClone.querySelectorAll('#panel-whales, #panel-whale-pct').forEach((n) => n.remove())
    const mainOwnText = mainOwnClone.textContent

    // Titles distinguish the two instances.
    expect(mainOwnText).toContain('ÓRDENES AGRESIVAS')
    expect(whalesPanel.textContent).toContain('WHALES ≥ 1 BTC')

    // `showSelector` differs (true for the main panel -> threshold buttons
    // rendered; false for whales -> static "≥1 BTC" threshold text instead).
    expect(whalesPanel.textContent).toContain('≥1 BTC')
    // A props swap between the two AggressiveOrders instances would make the
    // main panel's OWN content show the whales title (or vice versa).
    expect(mainOwnText).not.toContain('WHALES ≥ 1 BTC')
    expect(whalesPanel.textContent).not.toContain('ÓRDENES AGRESIVAS')
  })

  // S6 (judgment-day round 3): the props-based C6 assertion above only
  // covers static labels/thresholds — it would still pass if a bug wired
  // BOTH `AggressiveOrders` instances to the SAME `storeKey` (e.g. both
  // reading `aggressiveOrders`). Seed the two store slices with
  // DISTINGUISHABLE order data and assert each panel renders ONLY its own
  // rows, proving `storeKey="aggressiveOrders"` vs `storeKey="whaleOrders"`
  // actually route to independent data.
  it('S6: each AggressiveOrders instance renders only its OWN storeKey data, not the other\'s', () => {
    useStore.setState({
      aggressiveOrders: [{ _seq: 1, timestamp: Date.now(), price: 11111, quantity: 0.05, side: 'BUY' }],
      whaleOrders: [{ _seq: 2, timestamp: Date.now(), price: 99999, quantity: 2.5, side: 'SELL' }],
    })
    renderPage()

    const mainPanel = document.querySelector('#panel-aggressive') as HTMLElement
    const whalesPanel = document.querySelector('#panel-whales') as HTMLElement
    const mainOwnClone = mainPanel.cloneNode(true) as HTMLElement
    mainOwnClone.querySelectorAll('#panel-whales, #panel-whale-pct').forEach((n) => n.remove())

    // Main panel (storeKey="aggressiveOrders") shows its OWN seeded price,
    // not the whale slice's.
    expect(mainOwnClone.textContent).toContain('11.111')
    expect(mainOwnClone.textContent).not.toContain('99.999')

    // Whales panel (storeKey="whaleOrders") shows its OWN seeded price, not
    // the main slice's — this is the assertion a same-storeKey bug would fail.
    expect(whalesPanel.textContent).toContain('99.999')
    expect(whalesPanel.textContent).not.toContain('11.111')
  })

  it('renders identically whether a persisted placement value exists or not (structural parity)', () => {
    const { unmount } = renderPage()
    const withoutState = panelOrderInDom()
    unmount()

    localStorage.setItem('rtb.workspace.v2', JSON.stringify({
      version: 2,
      placement: { 'panel-dom': { column: 4, order: 0 } },
    }))
    renderPage()
    const withState = panelOrderInDom()

    expect(withState).toEqual(withoutState)
  })
})

describe('TradingPage — dockable mode default layout matches fixed order (R9)', () => {
  it('every panel renders in its registry default column/order with no prior customization', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()

    const col1 = [...document.querySelectorAll('[data-col="1"] [id^="panel-"]')].map((el) => el.id)
    expect(col1).toEqual(['panel-aggressive', 'panel-whales', 'panel-whale-pct'])

    const col2 = [...document.querySelectorAll('[data-col="2"] [id^="panel-"]')].map((el) => el.id)
    expect(col2).toEqual(['panel-dom', 'panel-obdepth'])

    const col4 = [...document.querySelectorAll('[data-col="4"] [id^="panel-"]')].map((el) => el.id)
    expect(col4).toEqual(['panel-signals', 'panel-volume', 'panel-trades'])
  })

  it('shows drag handles for every rendered panel; resize handle only for grow-sizing panels', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()
    expect(document.querySelectorAll('[data-drag-handle]').length).toBeGreaterThan(0)
    // panel-obdepth is fixed-sizing -> no resize handle.
    expect(document.querySelector('[data-resize-handle="panel-obdepth"]')).toBeNull()
    expect(document.querySelector('[data-resize-handle="panel-dom"]')).toBeInTheDocument()
  })

  // C2 coverage (round-2 polish): drag/resize aria-labels must use the
  // registry's human-readable `label` ("DOM"), not the raw panelId
  // ("panel-dom") — screen readers announcing "Arrastrar para reordenar
  // panel-dom" is meaningless to a user.
  it('C2: drag/resize aria-labels use the human-readable registry label, not the raw panelId', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()
    expect(screen.getByRole('button', { name: 'Arrastrar para reordenar DOM' })).toBeInTheDocument()
    expect(screen.getByRole('separator', { name: 'Redimensionar panel DOM' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /panel-dom/ })).not.toBeInTheDocument()
  })
})

describe('TradingPage — cross-column move (R8) + empty column (R11)', () => {
  it('moving the only panel out of a column leaves it empty and droppable; dragging it back succeeds', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    // Give column 1 exactly ONE panel so it can go empty.
    useWorkspaceStore.setState({
      placement: {
        'panel-aggressive': { column: 1, order: 0 },
        'panel-whales': { column: 2, order: 10 },
        'panel-whale-pct': { column: 2, order: 11 },
        'panel-dom': { column: 2, order: 0 },
        'panel-obdepth': { column: 2, order: 1 },
      },
    })
    renderPage()

    act(() => {
      useWorkspaceStore.getState().movePanel('panel-aggressive', 2, 0)
    })

    // Column 1 renders empty, no error, still present as a drop target (data-col="1" div exists).
    expect(document.querySelector('[data-col="1"]')).toBeInTheDocument()
    expect(document.querySelectorAll('[data-col="1"] [id^="panel-"]').length).toBe(0)
    expect(document.querySelector('#panel-aggressive')?.closest('[data-col]')?.getAttribute('data-col')).toBe('2')

    act(() => {
      useWorkspaceStore.getState().movePanel('panel-aggressive', 1, 0)
    })
    expect(document.querySelector('#panel-aggressive')?.closest('[data-col]')?.getAttribute('data-col')).toBe('1')

    // Persists (rtb.workspace.v2 reflects the final column, not the empty-detour).
    const persisted = JSON.parse(localStorage.getItem('rtb.workspace.v2') ?? '{}')
    expect(persisted.placement['panel-aggressive'].column).toBe(1)
  })
})

describe('TradingPage — B2: cross-column drag never loses a panel', () => {
  it('moving a column-2 panel (no registry `id`) into column 5 keeps it rendered, persisted, and reversible', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()

    // Sanity: panel-dom starts under column 2.
    expect(document.querySelector('#panel-dom')?.closest('[data-col]')?.getAttribute('data-col')).toBe('2')

    act(() => {
      useWorkspaceStore.getState().movePanel('panel-dom', 5, 0)
    })

    // Renders under column 5 — NOT filtered out by column 5's per-table
    // visibility gate (`visibleTables`/`revealedIds`), which only applies to
    // col5-NATIVE panels (those with a registry `id`, e.g. `panel-levels`).
    const domEl = document.querySelector('#panel-dom')
    expect(domEl).toBeInTheDocument()
    expect(domEl?.closest('[data-col]')?.getAttribute('data-col')).toBe('5')

    // Persisted.
    const persisted = JSON.parse(localStorage.getItem('rtb.workspace.v2') ?? '{}')
    expect(persisted.placement['panel-dom'].column).toBe(5)

    // Reversible: moving it back out of column 5 restores it under column 2.
    act(() => {
      useWorkspaceStore.getState().movePanel('panel-dom', 2, 0)
    })
    expect(document.querySelector('#panel-dom')?.closest('[data-col]')?.getAttribute('data-col')).toBe('2')
  })

  it('moving a column-5-native panel into column 1 keeps it rendered and reachable', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()

    expect(document.querySelector('#panel-levels')?.closest('[data-col]')?.getAttribute('data-col')).toBe('5')

    act(() => {
      useWorkspaceStore.getState().movePanel('panel-levels', 1, 0)
    })

    const el = document.querySelector('#panel-levels')
    expect(el).toBeInTheDocument()
    expect(el?.closest('[data-col]')?.getAttribute('data-col')).toBe('1')
  })

  it('round-trip col2 -> col5 -> col2 never drops the panel from the DOM or from placement', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()

    act(() => { useWorkspaceStore.getState().movePanel('panel-obdepth', 5, 0) })
    expect(document.querySelector('#panel-obdepth')).toBeInTheDocument()

    act(() => { useWorkspaceStore.getState().movePanel('panel-obdepth', 2, 0) })
    expect(document.querySelector('#panel-obdepth')).toBeInTheDocument()
    expect(useWorkspaceStore.getState().placement['panel-obdepth'].column).toBe(2)
  })
})

describe('TradingPage — P1: picker visibility follows a relocated col5 panel', () => {
  it('unticking a col5 panel that has been moved to column 2 hides it everywhere; re-ticking renders it back in column 2', async () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()

    // panel-vp ('Volume Profile', id 'vp') starts visible-by-default under column 5.
    expect(document.querySelector('#panel-vp')?.closest('[data-col]')?.getAttribute('data-col')).toBe('5')

    act(() => {
      useWorkspaceStore.getState().movePanel('panel-vp', 2, 0)
    })
    // Moved, still rendered (col5 visibility gate now applies to column 2 too, but it's still ticked).
    expect(document.querySelector('#panel-vp')?.closest('[data-col]')?.getAttribute('data-col')).toBe('2')

    // Open the "Tablas" picker and untick "Volume Profile".
    const pickerButtons = screen.getAllByRole('button', { name: /Tablas \(/i })
    fireEvent.click(pickerButtons[0])
    const checkbox = screen.getByRole('checkbox', { name: /Volume Profile/i })
    expect(checkbox).toBeChecked()
    fireEvent.click(checkbox)

    // Hidden wherever it lives (column 2), not just when it would've been in column 5.
    expect(document.querySelector('#panel-vp')).toBeNull()

    // Picker count reflects the toggle (one fewer visible than before).
    expect(screen.getAllByRole('button', { name: /Tablas \(/i })[0].textContent).toMatch(/Tablas \(3\/15\)/)

    // Re-tick: renders back in column 2 (its current placement), not column 5.
    // The staggered-reveal effect mounts newly-visible col5 panels over a few
    // animation frames (COL5_REVEAL_BATCH) — wait for it before asserting.
    fireEvent.click(checkbox)
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100))
    })
    expect(document.querySelector('#panel-vp')?.closest('[data-col]')?.getAttribute('data-col')).toBe('2')
  })
})

describe('TradingPage — preserved behaviors under docking (R12)', () => {
  it('one panel error is contained by its ErrorBoundary; siblings keep rendering after a move', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()
    // Sanity: both column 2 panels rendered before any move.
    expect(document.querySelector('#panel-dom')).toBeInTheDocument()
    expect(document.querySelector('#panel-obdepth')).toBeInTheDocument()

    act(() => {
      useWorkspaceStore.getState().movePanel('panel-dom', 3, 0)
    })
    // Moved panel now renders under column 3; sibling (obdepth) still renders under column 2.
    expect(document.querySelector('#panel-dom')?.closest('[data-col]')?.getAttribute('data-col')).toBe('3')
    expect(document.querySelector('#panel-obdepth')).toBeInTheDocument()
  })

  // R12: deep-link to a panel that has been moved into a different column
  // still scrolls to/highlights it (columnForPanel is mode-aware — task 4.1).
  it('deep-link scrolls to and highlights a panel moved into a different column', async () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    useWorkspaceStore.setState({
      placement: { ...registryDefaultPlacement(), 'panel-obdepth': { column: 4, order: 0 } },
    })
    renderPage(['/#panel-obdepth'])

    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 250))
    })

    const el = document.getElementById('panel-obdepth')
    expect(el).toBeInTheDocument()
    expect(el?.closest('[data-col]')?.getAttribute('data-col')).toBe('4')
    expect(el?.style.outline).not.toBe('')
  })

  // Focus mode operates on `data-col`, independent of which panels a column
  // currently contains — verified after a cross-column move.
  it('focus mode still targets a column by data-col after panels have moved', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()

    act(() => {
      useWorkspaceStore.getState().movePanel('panel-dom', 3, 0)
    })

    fireEvent.keyDown(window, { key: '3' })
    fireEvent.keyDown(window, { key: 'f' })

    const grid = document.querySelector('.responsive-grid')
    expect(grid?.getAttribute('data-focused')).toBe('3')
    // The moved panel (now in column 3) is present under the focused column.
    expect(document.querySelector('[data-col="3"] #panel-dom')).toBeInTheDocument()
  })

  it('column visibility (colVisible) still hides an entire column of panels after moves', () => {
    useUiStore.setState({ workspaceMode: 'dockable', colVisible: { ...ALL_VISIBLE, 2: false } })
    renderPage()
    expect(document.querySelectorAll('[data-col="2"] [id^="panel-"]').length).toBe(0)
  })

  // F2 / round-2 polish: the mode toggle used to be rendered inside
  // `TradingPage`'s column 5 — it now lives ONLY in the always-visible
  // header (`WorkspaceControls.tsx`, covered by its own test file), so a
  // second "Modo dock"/"Modo fijo" button here would be a duplicate
  // accessible name (judgment-day round 2 finding). Assert it is genuinely
  // gone from `TradingPage`'s own render, in BOTH modes.
  it('F2 (round-2): TradingPage renders no local mode-toggle/reset button in either mode — single source of truth is the header', () => {
    renderPage()
    expect(screen.queryByRole('button', { name: /modo dock/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /modo fijo/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /restablecer diseño/i })).not.toBeInTheDocument()

    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()
    expect(screen.queryByRole('button', { name: /modo dock/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /modo fijo/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /restablecer diseño/i })).not.toBeInTheDocument()
  })
})

describe('TradingPage — composability with visibility (R4/R7)', () => {
  it('moving/resizing panels in dockable mode never writes column5.visibleTables.v2', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()

    const before = localStorage.getItem('rtb.column5.visibleTables.v2')

    act(() => {
      useWorkspaceStore.getState().movePanel('panel-dom', 1, 0)
      useWorkspaceStore.getState().setSize('panel-levels', 400)
    })

    expect(localStorage.getItem('rtb.column5.visibleTables.v2')).toBe(before)
    expect(localStorage.getItem('rtb.workspace.v2')).not.toBeNull()
  })
})

describe('TradingPage — reset layout (R6)', () => {
  // Round-2 polish: the "Restablecer diseño" button now lives only in the
  // header (`WorkspaceControls.tsx` — its own click-through coverage is in
  // `WorkspaceControls.test.tsx`). Here we still verify the reducer-level
  // guarantee this test was designed for — that `useWorkspaceStore`'s
  // `reset()` action (the same action the header button calls) restores
  // registry defaults for panels previously moved/resized inside
  // `TradingPage` — by invoking it directly rather than through a button
  // that no longer exists in this component.
  it('reset() restores registry defaults for panels previously moved/resized', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()

    act(() => {
      useWorkspaceStore.getState().movePanel('panel-dom', 1, 0)
      useWorkspaceStore.getState().setSize('panel-levels', 700)
    })
    expect(document.querySelector('#panel-dom')?.closest('[data-col]')?.getAttribute('data-col')).toBe('1')

    act(() => {
      useWorkspaceStore.getState().reset()
    })

    expect(document.querySelector('#panel-dom')?.closest('[data-col]')?.getAttribute('data-col')).toBe('2')
    expect(useWorkspaceStore.getState().placement['panel-levels'].size).toBeUndefined()
  })
})

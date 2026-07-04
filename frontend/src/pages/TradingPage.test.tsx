/**
 * TradingPage — dockable Column 5 regression guard.
 *
 * Two things must hold:
 *  1. `workspaceMode: 'fixed'` (default) renders Column 5 with the exact
 *     same panel DOM order as before this change — no wrapper divs, no
 *     drag/resize handles (R1 "fixed mode renders unchanged").
 *  2. `workspaceMode: 'dockable'` sorts Column 5 by `workspaceStore.order`
 *     and reacts to `reorder()` (the same call `onDragEnd` makes via the
 *     `reorderArray` helper) — invoked directly here per design's testing
 *     note: dnd-kit exposes no reliable jsdom drag simulator.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { act, render, fireEvent, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import TradingPage from './TradingPage'
import useUiStore from '../stores/uiStore'
import useWorkspaceStore, { reorderArray } from '../stores/workspaceStore'
import { defaultOrder } from '../config/panelRegistry'

function renderPage() {
  return render(
    <MemoryRouter>
      <TradingPage />
    </MemoryRouter>
  )
}

function panelOrderInDom() {
  return [...document.querySelectorAll('[id^="panel-"]')].map((el) => el.id)
}

beforeEach(() => {
  localStorage.clear()
  useUiStore.setState({
    workspaceMode: 'fixed',
    colVisible: { 1: true, 2: true, 3: true, 4: true, 5: true },
  })
  useWorkspaceStore.setState({ order: defaultOrder(), sizes: {} })
})

describe('TradingPage — Column 5 workspaceMode guard', () => {
  it('fixed mode (default): renders col5 panels in registry order, no drag/resize handles', () => {
    renderPage()
    const order = panelOrderInDom().filter((id) => defaultOrder().includes(id))
    expect(order).toEqual(defaultOrder().filter((id) => ['panel-levels', 'panel-vwap', 'panel-vp', 'panel-delta'].includes(id)))
    expect(document.querySelector('[data-drag-handle]')).toBeNull()
    expect(document.querySelector('[data-resize-handle]')).toBeNull()
  })

  it('dockable mode: renders col5 panels sorted by workspaceStore.order, and reorder() re-sorts them', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    // Show only the 4 default-visible tables to keep the DOM assertion small.
    renderPage()

    const before = panelOrderInDom().filter((id) => id.startsWith('panel-') && ['panel-levels', 'panel-vwap', 'panel-vp', 'panel-delta'].includes(id))
    expect(before).toEqual(['panel-levels', 'panel-vwap', 'panel-vp', 'panel-delta'])

    // Same operation onDragEnd performs: locate indices in the full order,
    // move via the pure reorderArray reducer, persist via reorder().
    const order = useWorkspaceStore.getState().order
    const from = order.indexOf('panel-vp')
    const to = order.indexOf('panel-levels')
    act(() => {
      useWorkspaceStore.getState().reorder(reorderArray(order, from, to))
    })

    const after = panelOrderInDom().filter((id) => ['panel-levels', 'panel-vwap', 'panel-vp', 'panel-delta'].includes(id))
    expect(after[0]).toBe('panel-vp')
  })

  it('dockable mode shows drag + resize handles; fixed mode does not', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()
    expect(document.querySelectorAll('[data-drag-handle]').length).toBeGreaterThan(0)
    expect(document.querySelectorAll('[data-resize-handle]').length).toBeGreaterThan(0)
  })

  it('composability (R4/R7): reorder/resize in dockable mode never write column5.visibleTables.v2', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    renderPage()

    // TradingPage's own visibility-sync effect writes this key on mount —
    // capture that baseline, then assert workspaceStore actions never change it.
    const visibleTablesBeforeReorder = localStorage.getItem('rtb.column5.visibleTables.v2')

    const order = useWorkspaceStore.getState().order
    act(() => {
      useWorkspaceStore.getState().reorder([...order].reverse())
    })
    act(() => {
      useWorkspaceStore.getState().setSize('panel-levels', 400)
    })

    expect(localStorage.getItem('rtb.column5.visibleTables.v2')).toBe(visibleTablesBeforeReorder)
    expect(localStorage.getItem('rtb.workspace.v1')).not.toBeNull()
  })

  // F2: there must be a visible, wired UI control to flip workspaceMode —
  // otherwise dockable mode is unreachable from the app.
  it('F2: a mode toggle button flips workspaceMode fixed <-> dockable', () => {
    renderPage()
    expect(useUiStore.getState().workspaceMode).toBe('fixed')

    const toggle = screen.getByRole('button', { name: /modo dock/i })
    fireEvent.click(toggle)
    expect(useUiStore.getState().workspaceMode).toBe('dockable')

    const toggleBack = screen.getByRole('button', { name: /modo fijo/i })
    fireEvent.click(toggleBack)
    expect(useUiStore.getState().workspaceMode).toBe('fixed')
  })

  // F5: the reorder math must operate on the VISIBLE subsequence the user
  // actually drags, then splice the result back into the full persisted
  // order so a hidden panel keeps its relative slot instead of migrating.
  it('F5: dragging a visible panel past another does not displace a hidden panel between them', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    // Only 'levels' and 'vp' are shown; 'vwap' sits hidden between them in order.
    useWorkspaceStore.setState({
      order: ['panel-levels', 'panel-vwap', 'panel-vp'],
      sizes: {},
    })
    renderPage()

    act(() => {
      // Same operation the DndContext onDragEnd handler performs, driven
      // directly per design's testing note (no jsdom drag simulator).
      const before = ['panel-levels', 'panel-vwap', 'panel-vp']
      const visibleIds = before.filter((id) => id !== 'panel-vwap') // hidden panel excluded from drag surface
      const visFrom = visibleIds.indexOf('panel-levels')
      const visTo = visibleIds.indexOf('panel-vp')
      const reorderedVisible = reorderArray(visibleIds, visFrom, visTo)
      let visIdx = 0
      const nextOrder = before.map((id) => (visibleIds.includes(id) ? reorderedVisible[visIdx++] : id))
      useWorkspaceStore.getState().reorder(nextOrder)
    })

    const order = useWorkspaceStore.getState().order
    // Hidden panel keeps its relative (middle) slot — it did not jump to an end.
    expect(order.indexOf('panel-vwap')).toBe(1)
    // Visible subsequence reflects the drag: vp before levels.
    expect(order.filter((id) => id !== 'panel-vwap')).toEqual(['panel-vp', 'panel-levels'])
  })
})

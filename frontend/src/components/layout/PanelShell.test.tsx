/**
 * PanelShell — standalone render assertions (Stage 2: placement-shaped
 * store + sizing-kind awareness).
 *
 * jsdom lacks pointer/layout support for dnd-kit's sensors, so these tests
 * assert DOM structure only (drag handle + resize handle present, children
 * rendered) rather than simulating real drag/resize physics — per design's
 * Testing Strategy note.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { DndContext } from '@dnd-kit/core'
import { SortableContext, verticalListSortingStrategy } from '@dnd-kit/sortable'
import PanelShell, { DEFAULT_DOCK } from './PanelShell'
import useWorkspaceStore from '../../stores/workspaceStore'
import useStore from '../../hooks/useStore'

function renderShell(panelId = 'panel-test') {
  return render(
    <DndContext>
      <SortableContext items={[panelId]} strategy={verticalListSortingStrategy}>
        <PanelShell panelId={panelId}>
          <div>panel content</div>
        </PanelShell>
      </SortableContext>
    </DndContext>
  )
}

beforeEach(() => {
  localStorage.clear()
  useWorkspaceStore.setState({ placement: { 'panel-test': { column: 1, order: 0 } } })
})

describe('PanelShell', () => {
  it('renders its children', () => {
    renderShell()
    expect(screen.getByText('panel content')).toBeInTheDocument()
  })

  it('renders a drag handle for the given panelId', () => {
    renderShell('panel-cvd')
    expect(document.querySelector('[data-drag-handle="panel-cvd"]')).toBeInTheDocument()
  })

  it('renders a resize handle for an unregistered/grow-sizing panelId', () => {
    renderShell('panel-cvd')
    expect(document.querySelector('[data-resize-handle="panel-cvd"]')).toBeInTheDocument()
  })

  it('does NOT render a resize handle for a fixed-sizing registered panel', () => {
    useWorkspaceStore.setState({ placement: { 'panel-obdepth': { column: 2, order: 1 } } })
    renderShell('panel-obdepth')
    expect(document.querySelector('[data-resize-handle="panel-obdepth"]')).toBeNull()
    // Drag handle (reorder) is still present — only resize is gated by sizing.
    expect(document.querySelector('[data-drag-handle="panel-obdepth"]')).toBeInTheDocument()
  })

  it('applies a saved height from workspaceStore', () => {
    useWorkspaceStore.setState({ placement: { 'panel-test': { column: 1, order: 0, size: { height: 333 } } } })
    renderShell('panel-test')
    const shell = document.querySelector('[data-panel-shell="panel-test"]') as HTMLElement
    expect(shell.style.height).toBe('333px')
  })

  it('falls back to DEFAULT_DOCK height when no saved size and no registry minHeight', () => {
    renderShell('panel-test')
    const shell = document.querySelector('[data-panel-shell="panel-test"]') as HTMLElement
    expect(shell.style.height).toBe(`${DEFAULT_DOCK}px`)
  })

  it("falls back to the registry's minHeight when set and no saved size", () => {
    useWorkspaceStore.setState({ placement: { 'panel-footprint-live': { column: 3, order: 0 } } })
    renderShell('panel-footprint-live')
    const shell = document.querySelector('[data-panel-shell="panel-footprint-live"]') as HTMLElement
    expect(shell.style.height).toBe('280px')
  })

  // F1: a panel resized this session must fall back to the DOCKED DEFAULT
  // (no stale local override) after `reset()` — no page reload needed.
  it('falls back to the docked default height after reset(), even for a panel resized this session (F1)', () => {
    renderShell('panel-test')
    const handle = document.querySelector('[data-resize-handle="panel-test"]') as HTMLElement
    const shell = document.querySelector('[data-panel-shell="panel-test"]') as HTMLElement

    fireEvent.pointerDown(handle, { clientY: 100 })
    fireEvent.pointerMove(handle, { clientY: 250, buttons: 1 })
    fireEvent.pointerUp(handle, { clientY: 250 })

    // Committed to the store — reflected in rendered height.
    expect(useWorkspaceStore.getState().placement['panel-test']?.size?.height).toBeGreaterThan(0)
    expect(shell.style.height).not.toBe(`${DEFAULT_DOCK}px`)

    // Simulate "Reset layout": clears the store back to registry defaults
    // (no saved size for this panel).
    act(() => {
      useWorkspaceStore.setState({ placement: { 'panel-test': { column: 1, order: 0 } } })
    })

    // Bug F1 was: `liveHeight` local state never cleared, so the shell kept
    // showing the stale resized height forever. After the fix, height falls
    // back to the docked default (no saved size, no registry minHeight).
    expect(shell.style.height).toBe(`${DEFAULT_DOCK}px`)
  })

  // Re-judge P2: a plain click on the resize handle (pointerdown -> pointerup,
  // no pointermove in between) must not persist a size — only an actual drag
  // (height changed) should write to the store.
  it('a plain click on the resize handle (no move) does not persist a size', () => {
    renderShell('panel-test')
    const handle = document.querySelector('[data-resize-handle="panel-test"]') as HTMLElement

    fireEvent.pointerDown(handle, { clientY: 100 })
    fireEvent.pointerUp(handle, { clientY: 100 })

    expect(useWorkspaceStore.getState().placement['panel-test']?.size).toBeUndefined()
  })

  it('a real move (pointerdown -> pointermove -> pointerup) still persists the size', () => {
    renderShell('panel-test')
    const handle = document.querySelector('[data-resize-handle="panel-test"]') as HTMLElement

    fireEvent.pointerDown(handle, { clientY: 100 })
    fireEvent.pointerMove(handle, { clientY: 250, buttons: 1 })
    fireEvent.pointerUp(handle, { clientY: 250 })

    expect(useWorkspaceStore.getState().placement['panel-test']?.size?.height).toBeGreaterThan(0)
  })

  // F4: a pointermove that fires without an active drag (e.g. after
  // pointercancel, or a stray hover event with no buttons held) must not
  // silently resize the panel.
  it('ignores pointermove without an active drag / without the primary button held (F4)', () => {
    renderShell('panel-test')
    const handle = document.querySelector('[data-resize-handle="panel-test"]') as HTMLElement
    const shell = document.querySelector('[data-panel-shell="panel-test"]') as HTMLElement

    // No pointerdown fired: dragStateRef is null, this must be a no-op.
    fireEvent.pointerMove(handle, { clientY: 250, buttons: 1 })
    expect(shell.style.height).toBe(`${DEFAULT_DOCK}px`)

    // Start a drag, then cancel it — a subsequent pointermove (e.g. stray
    // hover) must not resume the resize.
    fireEvent.pointerDown(handle, { clientY: 100 })
    fireEvent.pointerCancel(handle)
    fireEvent.pointerMove(handle, { clientY: 400, buttons: 1 })
    expect(shell.style.height).toBe(`${DEFAULT_DOCK}px`)
    expect(useWorkspaceStore.getState().placement['panel-test']?.size).toBeUndefined()
  })

  // S3 fix (judgment-day round 3): style guide rule ("WS desconectado ->
  // datos con opacity reducida") applied to the shared panel content wrapper
  // via the global `connected` flag.
  describe('S3: reduced opacity while WS is disconnected', () => {
    it('dims the content wrapper while useStore.connected is false', () => {
      useStore.setState({ connected: false })
      renderShell()
      const content = screen.getByText('panel content').parentElement as HTMLElement
      expect(content.style.opacity).toBe('0.55')
    })

    it('renders full opacity once connected is true', () => {
      useStore.setState({ connected: true })
      renderShell()
      const content = screen.getByText('panel content').parentElement as HTMLElement
      expect(content.style.opacity).toBe('1')
    })
  })

  // R2 mitigation (judgment-day round 3, KNOWN LIMITATION — see
  // jd-round3-fixes.md): a cross-column drop unmounts/remounts PanelShell's
  // subtree (no `key` continuity across a column boundary). This asserts the
  // best-effort mitigation — PanelShell's OWN content wrapper's scrollTop
  // survives an unmount + fresh mount of the SAME panelId (what a real
  // cross-column move produces) — NOT a full fix for a component's own
  // nested/internal scroll container (e.g. a virtualized row list).
  describe('R2 mitigation: scroll position survives an unmount+remount for the same panelId', () => {
    it('restores the content wrapper scrollTop after a fresh mount of the same panelId', () => {
      const { unmount } = renderShell('panel-test')
      const content = screen.getByText('panel content').parentElement as HTMLElement
      Object.defineProperty(content, 'scrollTop', { value: 0, writable: true })
      content.scrollTop = 123
      fireEvent.scroll(content)
      unmount()

      renderShell('panel-test')
      const contentAfter = screen.getByText('panel content').parentElement as HTMLElement
      expect(contentAfter.scrollTop).toBe(123)
    })

    it('does NOT bleed one panelId\'s scroll position into a DIFFERENT panelId', () => {
      const { unmount } = renderShell('panel-a')
      const contentA = screen.getByText('panel content').parentElement as HTMLElement
      Object.defineProperty(contentA, 'scrollTop', { value: 0, writable: true })
      contentA.scrollTop = 456
      fireEvent.scroll(contentA)
      unmount()

      renderShell('panel-b')
      const contentB = screen.getByText('panel content').parentElement as HTMLElement
      expect(contentB.scrollTop).toBe(0)
    })
  })
})

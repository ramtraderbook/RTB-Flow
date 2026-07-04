/**
 * PanelShell — standalone render assertions.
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
import PanelShell from './PanelShell'
import useWorkspaceStore from '../../stores/workspaceStore'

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
  useWorkspaceStore.setState({ order: ['panel-test'], sizes: {} })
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

  it('renders a resize handle for the given panelId', () => {
    renderShell('panel-cvd')
    expect(document.querySelector('[data-resize-handle="panel-cvd"]')).toBeInTheDocument()
  })

  it('applies a saved height from workspaceStore', () => {
    useWorkspaceStore.setState({ order: ['panel-test'], sizes: { 'panel-test': { height: 333 } } })
    renderShell('panel-test')
    const shell = document.querySelector('[data-panel-shell="panel-test"]') as HTMLElement
    expect(shell.style.height).toBe('333px')
  })

  // F1: a panel resized this session must fall back to the default (no saved
  // size) height after `reset()` — no page reload, no stale local override.
  it('falls back to the default height after reset(), even for a panel resized this session (F1)', () => {
    renderShell('panel-test')
    const handle = document.querySelector('[data-resize-handle="panel-test"]') as HTMLElement
    const shell = document.querySelector('[data-panel-shell="panel-test"]') as HTMLElement

    fireEvent.pointerDown(handle, { clientY: 100 })
    fireEvent.pointerMove(handle, { clientY: 250, buttons: 1 })
    fireEvent.pointerUp(handle, { clientY: 250 })

    // Committed to the store — reflected in rendered height.
    expect(useWorkspaceStore.getState().sizes['panel-test']?.height).toBeGreaterThan(0)
    expect(shell.style.height).not.toBe('')

    // Simulate "Reset layout": clears the store back to registry defaults
    // (no saved size for this panel).
    act(() => {
      useWorkspaceStore.setState({ order: ['panel-test'], sizes: {} })
    })

    // Bug F1 was: `liveHeight` local state never cleared, so the shell kept
    // showing the stale resized height forever. After the fix, no saved
    // size means no inline height is applied.
    expect(shell.style.height).toBe('')
  })

  // Re-judge P2: a plain click on the resize handle (pointerdown -> pointerup,
  // no pointermove in between) must not persist a size — only an actual drag
  // (height changed) should write to the store.
  it('a plain click on the resize handle (no move) does not persist a size', () => {
    renderShell('panel-test')
    const handle = document.querySelector('[data-resize-handle="panel-test"]') as HTMLElement

    fireEvent.pointerDown(handle, { clientY: 100 })
    fireEvent.pointerUp(handle, { clientY: 100 })

    expect(useWorkspaceStore.getState().sizes['panel-test']).toBeUndefined()
  })

  it('a real move (pointerdown -> pointermove -> pointerup) still persists the size', () => {
    renderShell('panel-test')
    const handle = document.querySelector('[data-resize-handle="panel-test"]') as HTMLElement

    fireEvent.pointerDown(handle, { clientY: 100 })
    fireEvent.pointerMove(handle, { clientY: 250, buttons: 1 })
    fireEvent.pointerUp(handle, { clientY: 250 })

    expect(useWorkspaceStore.getState().sizes['panel-test']?.height).toBeGreaterThan(0)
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
    expect(shell.style.height).toBe('')

    // Start a drag, then cancel it — a subsequent pointermove (e.g. stray
    // hover) must not resume the resize.
    fireEvent.pointerDown(handle, { clientY: 100 })
    fireEvent.pointerCancel(handle)
    fireEvent.pointerMove(handle, { clientY: 400, buttons: 1 })
    expect(shell.style.height).toBe('')
    expect(useWorkspaceStore.getState().sizes['panel-test']).toBeUndefined()
  })
})

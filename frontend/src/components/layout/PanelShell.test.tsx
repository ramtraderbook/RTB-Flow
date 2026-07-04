/**
 * PanelShell — standalone render assertions.
 *
 * jsdom lacks pointer/layout support for dnd-kit's sensors, so these tests
 * assert DOM structure only (drag handle + resize handle present, children
 * rendered) rather than simulating real drag/resize physics — per design's
 * Testing Strategy note.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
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
})

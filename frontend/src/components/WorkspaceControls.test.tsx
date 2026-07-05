/**
 * WorkspaceControls.test.tsx — round-2 polish (judgment-day I3 follow-up).
 *
 * Both blind judges approved the header relocation of the dockable-workspace
 * controls (`WorkspaceModeToggleButton` + `WorkspaceResetButton`), but noted
 * zero direct test coverage for the new header-owned copies (the only
 * existing coverage exercised the now-removed column-5-local duplicates).
 * This file closes that gap:
 *  1. the toggle flips `workspaceMode` fixed <-> dockable in the store;
 *  2. the reset control only renders while `workspaceMode === 'dockable'`
 *     and calls the store's `reset()` action when clicked.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { WorkspaceModeToggleButton, WorkspaceResetButton } from './WorkspaceControls'
import useUiStore from '../stores/uiStore'
import useWorkspaceStore from '../stores/workspaceStore'

beforeEach(() => {
  useUiStore.setState({ workspaceMode: 'fixed' })
})

describe('WorkspaceModeToggleButton', () => {
  it('flips workspaceMode fixed -> dockable -> fixed in the store', () => {
    render(<WorkspaceModeToggleButton />)
    expect(useUiStore.getState().workspaceMode).toBe('fixed')

    fireEvent.click(screen.getByRole('button', { name: /modo dock/i }))
    expect(useUiStore.getState().workspaceMode).toBe('dockable')

    fireEvent.click(screen.getByRole('button', { name: /modo fijo/i }))
    expect(useUiStore.getState().workspaceMode).toBe('fixed')
  })
})

describe('WorkspaceResetButton', () => {
  it('renders nothing while workspaceMode is fixed', () => {
    useUiStore.setState({ workspaceMode: 'fixed' })
    const { container } = render(<WorkspaceResetButton />)
    expect(container).toBeEmptyDOMElement()
    expect(screen.queryByRole('button', { name: /restablecer diseño/i })).not.toBeInTheDocument()
  })

  it('renders and calls the workspace store reset() while workspaceMode is dockable', () => {
    useUiStore.setState({ workspaceMode: 'dockable' })
    useWorkspaceStore.setState({
      placement: { 'panel-dom': { column: 1, order: 0, size: { height: 700 } } },
    })

    render(<WorkspaceResetButton />)
    const resetBtn = screen.getByRole('button', { name: /restablecer diseño/i })
    fireEvent.click(resetBtn)

    expect(useWorkspaceStore.getState().placement['panel-dom']?.size).toBeUndefined()
  })
})

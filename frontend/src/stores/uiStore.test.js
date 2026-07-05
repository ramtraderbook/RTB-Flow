import { describe, it, expect, beforeEach, vi } from 'vitest'
import useUiStore from './uiStore'

// Reset localStorage + store state between tests since colVisible is persisted
// and computed at module load time from a getter (loadColVisible()).
beforeEach(() => {
  localStorage.clear()
  useUiStore.setState({
    tapePaused: false,
    hoveredTf: null,
    colVisible: { 1: true, 2: true, 3: true, 4: true, 5: true },
    workspaceMode: 'fixed',
  })
})

describe('uiStore — tapePaused', () => {
  it('toggleTapePaused flips the value', () => {
    expect(useUiStore.getState().tapePaused).toBe(false)
    useUiStore.getState().toggleTapePaused()
    expect(useUiStore.getState().tapePaused).toBe(true)
    useUiStore.getState().toggleTapePaused()
    expect(useUiStore.getState().tapePaused).toBe(false)
  })

  it('setTapePaused coerces truthy/falsy values to boolean', () => {
    useUiStore.getState().setTapePaused(1)
    expect(useUiStore.getState().tapePaused).toBe(true)
    useUiStore.getState().setTapePaused(0)
    expect(useUiStore.getState().tapePaused).toBe(false)
  })
})

describe('uiStore — setHoveredTf', () => {
  it('sets the hovered timeframe', () => {
    useUiStore.getState().setHoveredTf('5m')
    expect(useUiStore.getState().hoveredTf).toBe('5m')
  })

  it('calling with the SAME value is a no-op (same state reference, no needless update)', () => {
    useUiStore.getState().setHoveredTf('5m')
    const before = useUiStore.getState()
    useUiStore.getState().setHoveredTf('5m')
    const after = useUiStore.getState()
    expect(after).toBe(before)
  })

  it('calling with a different value produces a new state reference', () => {
    useUiStore.getState().setHoveredTf('5m')
    const before = useUiStore.getState()
    useUiStore.getState().setHoveredTf('15m')
    const after = useUiStore.getState()
    expect(after).not.toBe(before)
    expect(after.hoveredTf).toBe('15m')
  })
})

describe('uiStore — applyPreset', () => {
  it('sets colVisible so exactly the preset columns are true', () => {
    useUiStore.getState().applyPreset('scalping') // cols: [1, 2, 3]
    const cv = useUiStore.getState().colVisible
    expect(cv).toEqual({ 1: true, 2: true, 3: true, 4: false, 5: false })
  })

  it('falls back to "full" for an unknown preset name', () => {
    useUiStore.getState().applyPreset('nonexistent-preset')
    const cv = useUiStore.getState().colVisible
    expect(cv).toEqual({ 1: true, 2: true, 3: true, 4: true, 5: true })
  })
})

describe('uiStore — toggleColumn', () => {
  it('flips a column visibility', () => {
    useUiStore.getState().toggleColumn(3)
    expect(useUiStore.getState().colVisible[3]).toBe(false)
    useUiStore.getState().toggleColumn(3)
    expect(useUiStore.getState().colVisible[3]).toBe(true)
  })

  it('is a NO-OP when trying to hide the last remaining visible column', () => {
    useUiStore.setState({ colVisible: { 1: false, 2: false, 3: true, 4: false, 5: false } })
    const before = useUiStore.getState()
    useUiStore.getState().toggleColumn(3)
    const after = useUiStore.getState()
    // State reference unchanged (guard returns the same state object).
    expect(after).toBe(before)
    expect(after.colVisible[3]).toBe(true)
  })
})

describe('uiStore — showColumn', () => {
  it('forces a hidden column to visible', () => {
    useUiStore.setState({ colVisible: { 1: true, 2: true, 3: false, 4: true, 5: true } })
    useUiStore.getState().showColumn(3)
    expect(useUiStore.getState().colVisible[3]).toBe(true)
  })

  it('is a no-op if the column is already visible (same state reference)', () => {
    useUiStore.setState({ colVisible: { 1: true, 2: true, 3: true, 4: true, 5: true } })
    const before = useUiStore.getState()
    useUiStore.getState().showColumn(3)
    const after = useUiStore.getState()
    expect(after).toBe(before)
  })
})

describe('uiStore — workspaceMode', () => {
  it('defaults to "fixed"', () => {
    expect(useUiStore.getState().workspaceMode).toBe('fixed')
  })

  it('setWorkspaceMode updates the state', () => {
    useUiStore.getState().setWorkspaceMode('dockable')
    expect(useUiStore.getState().workspaceMode).toBe('dockable')
    useUiStore.getState().setWorkspaceMode('fixed')
    expect(useUiStore.getState().workspaceMode).toBe('fixed')
  })

  it('toggleWorkspaceMode flips fixed <-> dockable', () => {
    expect(useUiStore.getState().workspaceMode).toBe('fixed')
    useUiStore.getState().toggleWorkspaceMode()
    expect(useUiStore.getState().workspaceMode).toBe('dockable')
    useUiStore.getState().toggleWorkspaceMode()
    expect(useUiStore.getState().workspaceMode).toBe('fixed')
  })

  it('setWorkspaceMode("dockable") persists to localStorage and a fresh store instance restores it', async () => {
    useUiStore.getState().setWorkspaceMode('dockable')
    expect(localStorage.getItem('rtb.dashboard.workspaceMode.v1')).toBe('dockable')

    vi.resetModules()
    const fresh = (await import('./uiStore')).default
    expect(fresh.getState().workspaceMode).toBe('dockable')
  })
})

// T-c fix (judgment-day round 3): loadColVisible() runs at module-load time,
// so exercising it requires a fresh module instance (mirrors
// workspaceStore.test.ts's freshStore() pattern) instead of `setState`.
describe('uiStore — colVisible hydration sanitizes an all-hidden persisted value (T-c)', () => {
  it('falls back to the width-based preset when every persisted column is false', async () => {
    localStorage.setItem('rtb.dashboard.colVisible.v1', JSON.stringify({ 1: false, 2: false, 3: false, 4: false, 5: false }))
    vi.resetModules()
    const fresh = (await import('./uiStore')).default
    const cv = fresh.getState().colVisible
    expect(Object.values(cv).some(Boolean)).toBe(true)
  })

  it('a persisted value with AT LEAST one visible column is honored as-is (no sanitization)', async () => {
    localStorage.setItem('rtb.dashboard.colVisible.v1', JSON.stringify({ 1: false, 2: false, 3: true, 4: false, 5: false }))
    vi.resetModules()
    const fresh = (await import('./uiStore')).default
    expect(fresh.getState().colVisible).toEqual({ 1: false, 2: false, 3: true, 4: false, 5: false })
  })
})

/**
 * WorkspaceControls.tsx — global-header controls for the dockable workspace
 * (Stage 2 UI Dockable, judgment-day I3 fix; round-2 polish).
 *
 * `WorkspaceModeToggleButton` and the reset-layout button used to live ONLY
 * inside `TradingPage.tsx`'s column 5. Column 5 is hidden by the DEFAULT
 * `scalping` preset on screens narrower than ~2360px, which made the entire
 * dockable feature invisible out of the box. Both controls are exported here
 * so `Header.tsx` (ALWAYS visible, independent of any column preset) can
 * render them.
 *
 * Round-2 polish: the original I3 fix was additive (kept column-5-local
 * copies alongside these), which produced two identical "Modo dock" buttons
 * (duplicate accessible name) whenever column 5 was visible. The
 * column-5-local toggle and reset button were removed from `TradingPage.tsx`
 * — this module is now the SINGLE source of truth for both controls. Column
 * 5 keeps only its own `TableVisibilityPicker`, which is not redundant.
 */
import useUiStore from '../stores/uiStore'
import useWorkspaceStore from '../stores/workspaceStore'

const controlBtnStyle = {
  fontFamily: 'monospace',
  fontSize: '0.72rem',
  padding: '4px 10px',
  background: 'var(--color-panel-alt)',
  border: '1px solid var(--color-border)',
  borderRadius: 4,
  color: 'var(--color-text-secondary)',
  cursor: 'pointer',
} as const

/**
 * The only UI entry point to enable/disable the dockable workspace
 * (drag-reorder + resize, Stage 2: any column). Rendered exclusively by
 * `Header.tsx`, which is always visible regardless of column preset/width —
 * this is the SINGLE render site (round-2 polish removed the redundant
 * column-5-local copy).
 */
export function WorkspaceModeToggleButton() {
  const workspaceMode = useUiStore((s) => s.workspaceMode)
  const toggleWorkspaceMode = useUiStore((s) => s.toggleWorkspaceMode)
  const isDockable = workspaceMode === 'dockable'
  return (
    <button
      type="button"
      onClick={toggleWorkspaceMode}
      title={isDockable ? 'Volver al layout fijo' : 'Habilitar mover, reordenar y redimensionar paneles entre columnas'}
      aria-label={isDockable ? 'Cambiar a modo fijo' : 'Cambiar a modo dock'}
      style={controlBtnStyle}
    >
      {isDockable ? 'Modo fijo' : 'Modo dock'}
    </button>
  )
}

/**
 * "Restablecer diseño" — only rendered while `workspaceMode === 'dockable'`
 * (resetting only matters once placement has diverged from registry
 * defaults, which can only happen in dockable mode). Self-gating so callers
 * (e.g. `Header.tsx`, the SINGLE render site since round-2 polish) don't
 * need to duplicate the `workspaceMode` check.
 */
export function WorkspaceResetButton() {
  const workspaceMode = useUiStore((s) => s.workspaceMode)
  const resetWorkspace = useWorkspaceStore((s) => s.reset)
  if (workspaceMode !== 'dockable') return null
  return (
    <button
      type="button"
      onClick={() => resetWorkspace()}
      title="Restablecer columna, orden y tamaño de todos los paneles a los valores por defecto"
      style={controlBtnStyle}
    >
      Restablecer diseño
    </button>
  )
}

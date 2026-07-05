/**
 * WorkspaceControls.tsx — global-header controls for the dockable workspace
 * (Stage 2 UI Dockable, judgment-day I3 fix).
 *
 * `WorkspaceModeToggleButton` and the reset-layout button used to live ONLY
 * inside `TradingPage.tsx`'s column 5 (fixed mode: `:824`; dockable mode:
 * `:871-878`). Column 5 is hidden by the DEFAULT `scalping` preset on
 * screens narrower than ~2360px, which made the entire dockable feature
 * invisible out of the box. Both controls are exported here so `Header.tsx`
 * (ALWAYS visible, independent of any column preset) can render them too —
 * TradingPage's own column-5 controls are left in place (unaffected), so
 * this is an additive fix, not a relocation.
 */
import useUiStore from '../stores/uiStore'
import useWorkspaceStore from '../stores/workspaceStore'

const controlBtnStyle = {
  fontFamily: 'monospace',
  fontSize: '0.72rem',
  padding: '4px 10px',
  background: '#0f1b2d',
  border: '1px solid #1e3a5f',
  borderRadius: 4,
  color: '#cbd5e1',
  cursor: 'pointer',
} as const

/**
 * The only UI entry point to enable/disable the dockable workspace
 * (drag-reorder + resize, Stage 2: any column). Identical markup/behavior to
 * the column-5-local version — kept as a single shared implementation so
 * both render sites (header + column 5) never drift.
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
 * (mirrors the column-5 reset button's intent: resetting only matters once
 * placement has diverged from registry defaults, which can only happen in
 * dockable mode). Self-gating so callers (e.g. `Header.tsx`) don't need to
 * duplicate the `workspaceMode` check.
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

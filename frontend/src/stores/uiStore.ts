/**
 * uiStore.ts — estado transversal de UI (no de mercado).
 *
 * - tapePaused: congela el render del tape (ÓRDENES AGRESIVAS) sobre el último
 *   snapshot. UI-only: el store de mercado sigue acumulando por debajo.
 * - colVisible: qué columnas del dashboard (1-5) se muestran. Los presets por
 *   rol y los toggles individuales lo modifican. Persistido en localStorage.
 *
 * Responsive: en vez de encoger las 5 columnas hasta ilegibilidad en pantallas
 * angostas (el contenido tiene mínimos reales, ej. DOM ~446px), se muestran
 * MENOS columnas vía preset. En el primer load sin preferencia, se elige un
 * preset acorde al ancho de pantalla para que sea usable en 1920px de una.
 */

import { create } from 'zustand'
import { LAYOUT_PRESETS, presetForWidth } from '../config/layoutPresets'

const STORAGE_KEY = 'rtb.dashboard.colVisible.v1'
const WORKSPACE_MODE_STORAGE_KEY = 'rtb.dashboard.workspaceMode.v1'
const ALL_COLS = [1, 2, 3, 4, 5] as const

export type ColumnId = (typeof ALL_COLS)[number]
type ColVisible = Record<ColumnId, boolean>
type WorkspaceMode = 'fixed' | 'dockable'

interface UiState {
  tapePaused: boolean
  toggleTapePaused: () => void
  setTapePaused: (val: boolean) => void

  hoveredTf: string | null
  setHoveredTf: (tf: string | null) => void

  colVisible: ColVisible

  applyPreset: (name: string) => void
  toggleColumn: (n: ColumnId) => void
  showColumn: (n: ColumnId) => void

  // Column 5 workspace mode: 'fixed' (default, current static layout) or
  // 'dockable' (opt-in drag-reorder + resize, see workspaceStore.ts).
  workspaceMode: WorkspaceMode
  setWorkspaceMode: (mode: WorkspaceMode) => void
  toggleWorkspaceMode: () => void
}

function allVisible(): ColVisible {
  return { 1: true, 2: true, 3: true, 4: true, 5: true }
}

/** Preset-derived colVisible for the current screen width (first load / fallback). */
function presetColVisible(): ColVisible {
  const w = typeof window !== 'undefined' ? window.innerWidth : 2560
  const preset = LAYOUT_PRESETS[presetForWidth(w)] ?? LAYOUT_PRESETS.full
  const cv = {} as ColVisible
  for (const n of ALL_COLS) cv[n] = preset.cols.includes(n)
  return cv
}

function loadColVisible(): ColVisible {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (raw) {
      const parsed = JSON.parse(raw)
      if (parsed && typeof parsed === 'object') {
        // Merge defensivo: columnas faltantes caen visibles.
        const merged = { ...allVisible(), ...parsed }
        // T-c fix (judgment-day round 3): a persisted blob with EVERY column
        // explicitly `false` (e.g. hand-edited localStorage, or a future bug
        // that writes an all-hidden set) used to be honored verbatim,
        // reloading into a completely blank dashboard with no visible
        // recovery path. Sanitize: an all-hidden result falls back to the
        // same width-based preset used on a genuine first load.
        if (ALL_COLS.some((c) => merged[c])) return merged
      }
    }
  } catch { /* ignore */ }
  // Primer load (o merge saneado a all-hidden): preset según ancho de
  // pantalla (usable en 1920 de entrada).
  return presetColVisible()
}

function persist(colVisible: ColVisible): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(colVisible))
  } catch { /* ignore */ }
}

function loadWorkspaceMode(): WorkspaceMode {
  try {
    const raw = localStorage.getItem(WORKSPACE_MODE_STORAGE_KEY)
    if (raw === 'dockable' || raw === 'fixed') return raw
  } catch { /* ignore */ }
  return 'fixed'
}

function persistWorkspaceMode(mode: WorkspaceMode): void {
  try {
    localStorage.setItem(WORKSPACE_MODE_STORAGE_KEY, mode)
  } catch { /* ignore */ }
}

const useUiStore = create<UiState>()((set) => ({
  tapePaused: false,
  toggleTapePaused: () => set((s) => ({ tapePaused: !s.tapePaused })),
  setTapePaused: (val) => set({ tapePaused: !!val }),

  // TF linking: timeframe resaltado al pasar el mouse por una fila por-TF.
  // Todas las tablas por-TF resaltan la misma TF a la vez (scanning cross-panel).
  hoveredTf: null,
  setHoveredTf: (tf) => set((s) => (s.hoveredTf === tf ? s : { hoveredTf: tf })),

  colVisible: loadColVisible(),

  // Aplica un preset por rol (setea el set completo de columnas visibles).
  applyPreset: (name) => set(() => {
    const preset = LAYOUT_PRESETS[name] ?? LAYOUT_PRESETS.full
    const cv = {} as ColVisible
    for (const n of ALL_COLS) cv[n] = preset.cols.includes(n)
    persist(cv)
    return { colVisible: cv }
  }),

  // Toggle individual de una columna (fine control sobre el preset).
  // No permite ocultar la última columna visible (evita dashboard vacío).
  toggleColumn: (n) => set((s) => {
    const next = { ...s.colVisible, [n]: !s.colVisible[n] }
    if (!ALL_COLS.some((c) => next[c])) return s
    persist(next)
    return { colVisible: next }
  }),

  // Fuerza visible una columna (ej. deep-link a un panel de una columna oculta).
  showColumn: (n) => set((s) => {
    if (s.colVisible[n]) return s
    const next = { ...s.colVisible, [n]: true }
    persist(next)
    return { colVisible: next }
  }),

  workspaceMode: loadWorkspaceMode(),
  setWorkspaceMode: (mode) => set(() => {
    persistWorkspaceMode(mode)
    return { workspaceMode: mode }
  }),
  toggleWorkspaceMode: () => set((s) => {
    const mode: WorkspaceMode = s.workspaceMode === 'fixed' ? 'dockable' : 'fixed'
    persistWorkspaceMode(mode)
    return { workspaceMode: mode }
  }),
}))

export default useUiStore

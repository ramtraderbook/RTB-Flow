import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useLocation } from 'react-router-dom'
import {
  DndContext,
  DragOverlay,
  pointerWithin,
  rectIntersection,
  closestCorners,
  useDroppable,
  useSensor,
  useSensors,
  PointerSensor,
  KeyboardSensor,
  type CollisionDetection,
  type DragEndEvent,
  type DragStartEvent,
} from '@dnd-kit/core'
import { SortableContext, verticalListSortingStrategy, sortableKeyboardCoordinates } from '@dnd-kit/sortable'
import { useShallow } from 'zustand/react/shallow'
import useHotkeys from '../hooks/useHotkeys'
import useStore from '../hooks/useStore'
import useUiStore, { type ColumnId } from '../stores/uiStore'
import useWorkspaceStore, { orderedPanelIds, resolveDragEndAction, type Placement, type DragEndAction } from '../stores/workspaceStore'
import { COLUMN_TRACKS } from '../config/layoutPresets'
import { PANEL_REGISTRY, panelsForColumn, type PanelDef } from '../config/panelRegistry'
import HotkeysHelp from '../components/HotkeysHelp'
import ErrorBoundary from '../components/ErrorBoundary'
import PanelShell from '../components/layout/PanelShell'
import DomTable from '../components/DomTable'
// SignalPanel, StrategiesTable, SignalHistoryTable, P1AlertsPanel removidos del dashboard
import AggressiveOrders from '../components/AggressiveOrders'
import WhalePercentiles from '../components/WhalePercentiles'
import VolumeAnalysisTable from '../components/VolumeAnalysisTable'
import TradeActivityTable from '../components/TradeActivityTable'
import FootprintLiveTable from '../components/FootprintLiveTable'
import DomPanel from '../components/DomPanel'
import OBDepthTable from '../components/OBDepthTable'
import SignalsHistoryPanel from '../components/signals/SignalsHistoryPanel'

// Column 5 (indicator column) panel registry — hoisted to config/panelRegistry.ts
// so workspaceStore can compute defaults/merge against it without importing
// TradingPage.tsx. Kept as a local alias here to minimize the diff below.
// Stage 2: PANEL_REGISTRY now describes ALL columns 1-5 — COLUMN5_TABLES
// stays scoped to column 5 only (via `panelsForColumn`) so this alias keeps
// feeding EXACTLY what it fed before (the fixed-mode branch below, and the
// column-5-only visibility picker, are both untouched by the widening).
const COLUMN5_TABLES = panelsForColumn(5)

// Only panels consuming node indicators are dimmed; capture and depth stay live.
const NODE_INDICATOR_PANELS = new Set([
  'panel-whale-pct', 'panel-volume', 'panel-trades',
  'panel-levels', 'panel-vwap', 'panel-vp', 'panel-oi', 'panel-netpos',
  'panel-delta', 'panel-cvd', 'panel-imbalance', 'panel-absorption',
  'panel-liq', 'panel-trapped', 'panel-sweeps',
])

function useIndicatorOpacity(panelId: string) {
  const stale = useStore((s) => s.indicatorSource?.mode === 'node' && !s.indicatorSource.fresh)
  return stale && NODE_INDICATOR_PANELS.has(panelId) ? 0.55 : 1
}

function IndicatorPanel({ id, style, children }: { id: string, style: React.CSSProperties, children: ReactNode }) {
  const opacity = useIndicatorOpacity(id)
  return <div id={id} style={{ ...style, opacity, transition: 'opacity 0.3s ease' }}>{children}</div>
}

// Memoized wrapper so an unrelated parent re-render (e.g. header state) does not
// cascade into all 16 table components. `t` comes from the module-level constant
// so its reference is always stable — shallow comparison always short-circuits.
const Col5TableCell = memo(function Col5TableCell({ t }: { t: any }) {
  const Cmp = t.Component
  const opacity = useIndicatorOpacity(t.panelId)
  return (
    <div id={t.panelId} className={t.shell || undefined} style={{ flexShrink: 0, opacity, transition: 'opacity 0.3s ease' }}>
      <ErrorBoundary name={t.label}>
        <Cmp />
      </ErrorBoundary>
    </div>
  )
})

// Stage 2: generic panel cell for the cross-column dockable render (any
// column, any registry entry — including entries with `props`, e.g. Column
// 1's two `AggressiveOrders` instances). Kept distinct from `Col5TableCell`
// so the fixed-mode branch (which only ever uses `Col5TableCell`) is never
// touched by this addition.
const PanelCell = memo(function PanelCell({ def }: { def: PanelDef }) {
  const Cmp = def.Component
  const opacity = useIndicatorOpacity(def.panelId)
  return (
    <div id={def.panelId} className={def.shell || undefined} style={{ flexShrink: 0, opacity, transition: 'opacity 0.3s ease' }}>
      <ErrorBoundary name={def.label}>
        <Cmp {...(def.props || {})} />
      </ErrorBoundary>
    </div>
  )
})

// H3 fix — lightweight `DragOverlay` clone (label + drag glyph only, no
// heavy `Component`/state) shown while a panel is being dragged. Rendering
// the ACTUAL wrapped table here would double-mount it (duplicate WS
// subscriptions, duplicate virtualization instances) — this is intentionally
// a dumb visual stand-in, not a functional copy.
const DragOverlayGhost = memo(function DragOverlayGhost({ panelId }: { panelId: string }) {
  const def = PANEL_REGISTRY.find((p) => p.panelId === panelId)
  if (!def) return null
  return (
    <div
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 8,
        padding: '6px 12px',
        background: 'var(--color-panel)',
        border: '1px solid var(--color-focus-ring)',
        borderRadius: 4,
        boxShadow: '0 8px 24px rgba(0,0,0,0.5)',
        fontFamily: 'monospace',
        fontSize: '0.78rem',
        color: 'var(--color-text)',
        cursor: 'grabbing',
      }}
    >
      <span aria-hidden>⠿</span>
      <span>{def.label}</span>
    </div>
  )
})

const DEFAULT_VISIBLE = { levels: true, vwap: true, vp: true, delta: true, hourly_flow: true }
const STORAGE_KEY = 'rtb.column5.visibleTables.v3'

function loadVisibleTables() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return { ...DEFAULT_VISIBLE }
    const parsed = JSON.parse(raw)
    if (parsed && typeof parsed === 'object') return parsed
  } catch { /* ignore */ }
  return { ...DEFAULT_VISIBLE }
}

function TableVisibilityPicker({ visible, setVisible }) {
  const [open, setOpen] = useState(false)
  const wrapRef = useRef(null)

  useEffect(() => {
    if (!open) return
    const onDoc = (e) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target)) setOpen(false)
    }
    document.addEventListener('mousedown', onDoc)
    return () => document.removeEventListener('mousedown', onDoc)
  }, [open])

  const visibleCount = COLUMN5_TABLES.filter(t => visible[t.id]).length
  const total = COLUMN5_TABLES.length

  const toggle = (id) => setVisible(v => ({ ...v, [id]: !v[id] }))
  const showOnlyDefault = () => setVisible({ ...DEFAULT_VISIBLE })
  const showAll = () => setVisible(Object.fromEntries(COLUMN5_TABLES.map(t => [t.id, true])))
  const hideAll = () => setVisible({})

  const grouped = useMemo(() => {
    const g: Record<string, any[]> = {}
    for (const t of COLUMN5_TABLES) {
      if (!g[t.group]) g[t.group] = []
      g[t.group].push(t)
    }
    return g
  }, [])

  return (
    <div ref={wrapRef} style={{ position: 'relative', padding: '4px 2px 0 2px', display: 'flex', justifyContent: 'flex-end', flexShrink: 0 }}>
      <button
        type="button"
        onClick={() => setOpen(o => !o)}
        style={{
          fontFamily: 'monospace',
          fontSize: '0.72rem',
          padding: '4px 10px',
          background: 'var(--color-panel)',
          border: '1px solid var(--color-border)',
          borderRadius: 4,
          color: 'var(--color-text-secondary)',
          cursor: 'pointer',
          userSelect: 'none',
        }}
      >
        ⚙ Tablas ({visibleCount}/{total})
      </button>
      {open && (
        <div
          style={{
            position: 'absolute',
            top: 'calc(100% + 4px)',
            right: 0,
            zIndex: 9999,
            width: 280,
            maxHeight: 460,
            overflowY: 'auto',
            background: 'var(--color-panel)',
            border: '1px solid var(--color-border)',
            borderRadius: 6,
            boxShadow: '0 8px 32px rgba(0,0,0,0.8)',
            padding: 10,
            fontFamily: 'monospace',
            fontSize: '0.72rem',
            color: 'var(--color-text-secondary)',
          }}
        >
          <div style={{ display: 'flex', gap: 6, marginBottom: 8, flexWrap: 'wrap' }}>
            <button type="button" className="bg-border" onClick={showOnlyDefault} style={pickerBtn}>Solo default</button>
            <button type="button" className="bg-border" onClick={showAll} style={pickerBtn}>Mostrar todo</button>
            <button type="button" className="bg-border" onClick={hideAll} style={pickerBtn}>Ocultar todo</button>
          </div>
          {Object.entries(grouped).map(([group, items]) => (
            <div key={group} style={{ marginBottom: 8 }}>
              <div style={{ color: 'var(--color-text-muted)', fontSize: '0.65rem', textTransform: 'uppercase', letterSpacing: 0.5, marginBottom: 4 }}>{group}</div>
              {items.map(t => (
                <label key={t.id} style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '3px 2px', cursor: 'pointer' }}>
                  <input type="checkbox" checked={!!visible[t.id]} onChange={() => toggle(t.id)} />
                  <span>{t.label}</span>
                </label>
              ))}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

const pickerBtn = {
  fontFamily: 'monospace',
  fontSize: '0.68rem',
  padding: '3px 8px',
  border: '1px solid var(--color-border-strong)',
  borderRadius: 3,
  color: 'var(--color-text-secondary)',
  cursor: 'pointer',
}

// Number of col5 panels to reveal per animation frame when newly visible panels appear.
// At 3 per frame (~16ms each) all 16 panels mount within ~5 frames (~83ms), well
// before the 150ms deep-link scroll timeout, so document.getElementById(panelId)
// is always present when the scroll fires.
const COL5_REVEAL_BATCH = 3

// Mapa panelId → columna del dashboard (para revelar la columna en deep-links).
// Stage 1 static map — used ONLY when `workspaceMode === 'fixed'` (Stage 2's
// `columnForPanel` below derives dockable-mode columns from `placement`).
const PANEL_TO_COLUMN = {
  'panel-aggressive': 1, 'panel-whales': 1, 'panel-whale-pct': 1,
  'panel-dom': 2, 'panel-obdepth': 2,
  'panel-footprint-live': 3, 'panel-passive-levels': 3,
  'panel-signals': 4, 'panel-volume': 4, 'panel-trades': 4,
}

/**
 * Resolves which column a panel is currently in — mode-aware (R12/task 4.1):
 * in `dockable` mode, derived from the live `placement` map (so a moved
 * panel resolves to its NEW column); in `fixed` mode, the static Stage-1 map
 * (`PANEL_TO_COLUMN` + col5 membership) — never reads `placement` in fixed
 * mode, keeping the fixed path fully decoupled from Stage 2 state.
 */
// T1 fix: a raw placement `column` number was previously cast straight to
// `ColumnId` (1|2|3|4|5) with no validation — a corrupt/out-of-range value
// (which `workspaceStore`'s own `movePanel` now rejects, but any OLDER
// persisted `rtb.workspace.v2` blob predates that guard and could still hold
// one) would silently resolve to a non-existent column. Validate before the
// cast; anything else resolves to `null` (deep-link/focus code already
// treats `null` as "nothing to reveal/scroll to").
function isValidColumnId(n: unknown): n is ColumnId {
  return typeof n === 'number' && Number.isInteger(n) && n >= 1 && n <= 5
}

function columnForPanel(panelId: string, mode: 'fixed' | 'dockable', placement: Placement): ColumnId | null {
  if (mode === 'dockable') {
    const c = placement[panelId]?.column
    return isValidColumnId(c) ? c : null
  }
  if (PANEL_TO_COLUMN[panelId]) return PANEL_TO_COLUMN[panelId] as ColumnId
  // Los paneles de col5 viven en COLUMN5_TABLES.
  if (COLUMN5_TABLES.some((t) => t.panelId === panelId)) return 5
  return null
}

/**
 * C1: pure, framework-free helper backing the I2 out-of-bounds-cancel branch
 * of `collisionDetectionStrategy` below — extracted so it's directly
 * unit-testable without simulating a real dnd-kit pointer drag (jsdom has no
 * reliable pointer sensor, see design's Testing Strategy note). `null`/
 * `undefined` pointer or rect (e.g. a keyboard-driven drag, which has no
 * `pointerCoordinates`) is treated as "not outside" — the caller falls
 * through to its normal `closestCorners` behavior.
 */
export function isPointerOutsideRect(
  pointer: { x: number; y: number } | null | undefined,
  rect: { left: number; right: number; top: number; bottom: number } | null | undefined,
): boolean {
  if (!pointer || !rect) return false
  return pointer.x < rect.left || pointer.x > rect.right || pointer.y < rect.top || pointer.y > rect.bottom
}

/**
 * T-b fix (judgment-day round 3): pure, framework-free helper backing
 * `handleDragEnd`'s `isBelow` computation — given the active panel's
 * (translated) rect and the `over` panel's rect from a dnd-kit
 * `DragEndEvent`, resolves whether the pointer ended up over the LOWER half
 * of the `over` panel (vertical midpoint comparison). `null`/`undefined`
 * inputs (e.g. `over` resolved to a column container, which has no
 * meaningful "half") are treated as "not below" — same before/after
 * semantics as before this fix.
 */
export function isDropBelow(
  activeRect: { top: number; bottom: number } | null | undefined,
  overRect: { top: number; bottom: number } | null | undefined,
): boolean {
  if (!activeRect || !overRect) return false
  const activeCenter = (activeRect.top + activeRect.bottom) / 2
  const overCenter = (overRect.top + overRect.bottom) / 2
  return activeCenter > overCenter
}

/**
 * T-a fix (judgment-day round 3): pure helper deriving an EFFECTIVE
 * `colVisible` for drag-resolution purposes — when focus mode is active
 * (`focusedColumn !== null`), every column OTHER than the focused one is
 * treated as invisible, regardless of its real `colVisible` entry. Reuses
 * `resolveDragMove`/`resolveDragEndAction`'s existing "an invisible column is
 * always an empty target" guard (T-d) instead of duplicating the check, so a
 * drag/drop resolved while focus mode hides the other 4 columns can never
 * land a panel in one of them — only the focused column (or no-op) is
 * reachable. Outside focus mode (`focusedColumn === null`), returns
 * `colVisible` UNCHANGED (by reference) — zero behavior change.
 */
export function focusScopedColVisible(
  colVisible: Record<number, boolean>,
  focusedColumn: number | null,
): Record<number, boolean> {
  if (focusedColumn === null) return colVisible
  const scoped: Record<number, boolean> = {}
  for (const n of [1, 2, 3, 4, 5]) scoped[n] = n === focusedColumn
  return scoped
}

/**
 * S8 fix (judgment-day round 3): `handleDragEnd`'s ENTIRE decision logic
 * (focus-scoping the colVisible guard, computing `isBelow`, resolving the
 * store action) — extracted to an exported, directly-testable function so
 * the drag-end adapter's own glue (not just the pieces it calls) has direct
 * test coverage, without needing to simulate a real dnd-kit drag in jsdom.
 * `handleDragEnd` itself is now a thin caller: run this, dispatch the ONE
 * resulting action (or no-op if `null`).
 */
export function resolveDragEndEventAction(
  event: Pick<DragEndEvent, 'active' | 'over'>,
  placement: Placement,
  colVisible: Record<number, boolean>,
  focusedColumn: number | null,
): DragEndAction | null {
  const { active, over } = event
  const effectiveColVisible = focusScopedColVisible(colVisible, focusedColumn)
  const isBelow = isDropBelow(active.rect.current.translated, over?.rect ?? null)
  return resolveDragEndAction(
    placement,
    effectiveColVisible,
    String(active.id),
    over ? String(over.id) : null,
    isBelow,
  )
}

// Resalta brevemente una columna del dashboard y la trae a la vista (scroll
// horizontal del layout). Reutiliza el mismo highlight que el deep-link de hash.
function focusColumn(n) {
  const el = document.querySelector(`[data-col="${n}"]`) as HTMLElement | null
  if (!el) return
  el.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' })
  el.style.outline = '2px solid var(--color-focus-ring)'
  el.style.outlineOffset = '-2px'
  el.style.transition = 'outline 0.3s ease'
  setTimeout(() => {
    el.style.outline = ''
    el.style.outlineOffset = ''
    el.style.transition = ''
  }, 1200)
}

// Stable empty-array reference for an invisible column's id list — avoids
// creating a new `[]` (and therefore a spurious re-render via `useShallow`'s
// shallow-array-compare, which treats two DIFFERENT empty array instances as
// equal by content but still needs a reference to compare against) on every
// selector call while the column stays hidden.
const EMPTY_PANEL_IDS: string[] = []

/**
 * Stage 2 — one dockable column: a dnd-kit droppable (so it stays a valid
 * drop target even with zero panels, R11) wrapping a `SortableContext` over
 * that column's current panels. Panel content is rendered through the
 * shared `PanelShell` (drag handle + sizing-aware resize) — never
 * duplicated from the fixed-mode `Col5TableCell` path.
 *
 * P2 fix (judgment-day round 2): wrapped in `React.memo` — combined with
 * `TradingPage` no longer holding a reactive whole-`placement` subscription
 * (see the `movePanelAction`/`col5PanelVisible` comments above), a drop now
 * only re-renders the columns whose own `useShallow`-scoped `placement`
 * slice actually changed (source + target), not all 5.
 */
const DockableColumn = memo(function DockableColumn({
  column,
  minWidth,
  extraTop,
  filterIds,
  focusedColumn = null,
}: {
  column: 1 | 2 | 3 | 4 | 5
  minWidth: string
  extraTop?: ReactNode
  filterIds?: (id: string) => boolean
  /** T-a fix: focus mode's currently-focused column (null = no focus). */
  focusedColumn?: number | null
}) {
  // S1 fix (judgment-day round 3): subscribe to a SCALAR, column-scoped
  // slice (`colVisible[column]`) instead of the whole `colVisible` object —
  // toggling one column's visibility used to re-render every `DockableColumn`
  // (each read the same object reference's identity change). Now only the
  // column whose OWN boolean flips re-renders.
  const isVisible = useUiStore((s) => !!s.colVisible[column])
  // T4 fix: a hidden column's droppable used to stay ENABLED, so a
  // keyboard-driven dnd-kit move (Space/arrows, not a pointer drag) could
  // still resolve `over` to `col-N` for a column the user can't even see and
  // drop the panel into it — invisible until the user re-shows that column.
  // `disabled` removes it from collision resolution entirely while hidden.
  // T-a fix: ALSO disabled while focus mode is active and this isn't the
  // focused column — a focus-hidden column must be just as unreachable to a
  // real drag as a `colVisible`-hidden one (see `focusScopedColVisible`,
  // which mirrors this same rule for the pure drag-resolution helpers).
  const isFocusHidden = focusedColumn !== null && focusedColumn !== column
  const { setNodeRef } = useDroppable({ id: `col-${column}`, disabled: !isVisible || isFocusHidden })

  // H4 fix: subscribe to a shallow-compared, column-scoped slice (just this
  // column's ordered panelIds) instead of the WHOLE `placement` map. Any
  // drag/resize on ANOTHER column produces a new `placement` object
  // reference but (usually) the SAME ordered id array content for THIS
  // column, so `useShallow` short-circuits the re-render — a drag now only
  // re-renders the source + target columns, not all 5.
  const panelIds = useWorkspaceStore(
    useShallow((s) => (isVisible ? orderedPanelIds(s.placement, undefined, column) : EMPTY_PANEL_IDS))
  )

  // B2 fix: a panel WITHOUT a registry `id` (i.e. any column 1-4 panel, or
  // any panel that isn't part of column 5's per-table visibility picker) is
  // NEVER gated by `filterIds` — only col5-native panels (which DO declare
  // `id`) are subject to `visibleTables`/`revealedIds`. Previously `filterIds`
  // ran against `d.id ?? d.panelId`, so a col1-4 panel dragged into column 5
  // was checked against `visibleTables[panelId]` (always undefined for a
  // non-col5-native id) and silently filtered out of the render AND the
  // persisted placement — the panel would vanish until a manual
  // localStorage/reset recovery. Panels dragged the other way (col5 -> col1-4)
  // are unaffected: columns 1-4 never pass `filterIds` at all.
  const defs = useMemo(() => {
    const base = panelIds
      .map((id) => PANEL_REGISTRY.find((p) => p.panelId === id))
      .filter((d): d is PanelDef => d !== undefined)
    return filterIds ? base.filter((d) => d.id === undefined || filterIds(d.id)) : base
  }, [panelIds, filterIds])

  const isCol5 = column === 5

  return (
    <div
      ref={setNodeRef}
      data-col={column}
      className={isCol5 ? 'indicator-column-container' : 'fixed-dashboard-column'}
      style={{
        display: isVisible ? 'flex' : 'none',
        flexDirection: 'column',
        height: '100%',
        gap: '8px',
        minWidth,
        // I4 fix: columns 1-4 previously used `overflow: 'hidden'` with no
        // scroll, so stacking several panels in a dockable column clipped
        // the lower ones (and their drag/resize handles) instead of
        // scrolling to them. Column 5 already scrolled — give 1-4 the same
        // vertical scroll behavior in dockable mode (fixed mode is
        // untouched, see the byte-identical guard above).
        overflow: undefined,
        overflowY: 'auto',
        overflowX: isCol5 ? 'hidden' : undefined,
        width: isCol5 ? '100%' : undefined,
        containerType: isCol5 ? 'inline-size' : undefined,
        containerName: isCol5 ? 'indicator-column' : undefined,
      }}
    >
      {extraTop}
      <SortableContext items={defs.map((d) => d.panelId)} strategy={verticalListSortingStrategy}>
        {defs.map((d) => (
          <PanelShell key={d.panelId} panelId={d.panelId}>
            <PanelCell def={d} />
          </PanelShell>
        ))}
      </SortableContext>
    </div>
  )
})

export default function TradingPage() {
  const location = useLocation()
  const col5Ref = useRef(null)
  // I2 fix: bounds check for the collision strategy below — lets us tell
  // "pointer is outside every droppable but still inside the grid" (fall
  // back to closestCorners, same as before) apart from "pointer is outside
  // the grid entirely" (no collision at all -> drop is a no-op cancel).
  const gridRef = useRef<HTMLDivElement | null>(null)
  const [visibleTables, setVisibleTables] = useState(loadVisibleTables)
  const [helpOpen, setHelpOpen] = useState(false)
  // Focus mode: columna a pantalla completa (null = layout normal). activeCol
  // recuerda la última columna seleccionada con 1-5 para que `f` sepa cuál enfocar.
  const [focusedCol, setFocusedCol] = useState(null)
  const [activeCol, setActiveCol] = useState(1)
  const toggleTapePaused = useUiStore((s) => s.toggleTapePaused)

  // Column 5 workspace mode: 'fixed' (default, byte-identical to pre-change
  // render) or 'dockable' (opt-in drag-reorder + resize, see workspaceStore.ts
  // and PanelShell.tsx). Fixed path below is untouched by this branch.
  const workspaceMode = useUiStore((s) => s.workspaceMode)

  // Stage 2 — placement reducers for the cross-column dockable grid.
  // P2 fix (judgment-day round 2): the drag handlers/deep-link resolution
  // below need the FULL placement map to resolve source/target columns, but
  // they only ever read it at EVENT time (drag end, hash change) — not on
  // every render. Previously this was a reactive `useWorkspaceStore((s) =>
  // s.placement)` subscription, which re-rendered `TradingPage` (and,
  // through props, every `DockableColumn`) on EVERY drop, even though
  // `DockableColumn` itself only reads its own column-scoped slice (H4).
  // Reading `useWorkspaceStore.getState().placement` on demand inside the
  // handlers removes that whole-map subscription — a drop now only
  // re-renders the source + target `DockableColumn`s (each memoized below),
  // not `TradingPage` itself.
  const movePanelAction = useWorkspaceStore((s) => s.movePanel)
  const reorderInColumnAction = useWorkspaceStore((s) => s.reorderInColumn)
  const [activeDragId, setActiveDragId] = useState<string | null>(null)
  // I1 fix: without an activation constraint, a plain click (mousedown +
  // mouseup with near-zero pointer movement, e.g. a stray click that lands
  // on the drag handle) starts a full drag/sort cycle. Requiring 6px of
  // pointer travel before dnd-kit arms the drag lets a click-without-drag
  // pass through untouched while still feeling instant for an intentional
  // drag.
  const dockSensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 6 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  )

  // Columnas visibles (presets por rol / toggles). Grid dinámico + responsive:
  // solo se renderizan las visibles y el template se arma con sus tracks; la
  // última visible crece (1fr) para llenar el ancho.
  const colVisible = useUiStore((s) => s.colVisible)
  const visibleCols = useMemo(() => [1, 2, 3, 4, 5].filter((n) => colVisible[n]), [colVisible])
  const gridTemplateColumns = useMemo(() => {
    if (visibleCols.length === 0) return '1fr'
    return visibleCols
      .map((n, i) => (i === visibleCols.length - 1 ? `minmax(${COLUMN_TRACKS[n].min}, 1fr)` : COLUMN_TRACKS[n].track))
      .join(' ')
  }, [visibleCols])

  // Foco efectivo: si la columna enfocada quedó oculta (cambio de preset), el
  // foco se ignora en render (sin sincronizar estado en un effect).
  const effectiveFocusedCol = focusedCol !== null && colVisible[focusedCol] ? focusedCol : null

  // Selecciona una columna (1-5) solo si está visible: si hay foco activo, cambia
  // el foco a esa columna; si no, hace scroll + highlight.
  const selectColumn = (n) => {
    if (!colVisible[n]) return
    setActiveCol(n)
    if (focusedCol !== null) setFocusedCol(n)
    else focusColumn(n)
  }

  // Enfoca la columna activa si está visible; si no, la primera visible.
  const toggleFocus = () => setFocusedCol((c) => {
    if (c !== null) return null
    return colVisible[activeCol] ? activeCol : (visibleCols[0] ?? null)
  })

  // Atajos: 1-5 seleccionan/enfocan columnas, f alterna pantalla completa,
  // Space pausa el tape, ? abre la ayuda, Escape sale del foco o cierra la ayuda.
  useHotkeys({
    '1': () => selectColumn(1),
    '2': () => selectColumn(2),
    '3': () => selectColumn(3),
    '4': () => selectColumn(4),
    '5': () => selectColumn(5),
    'f': toggleFocus,
    'F': toggleFocus,
    ' ': () => toggleTapePaused(),
    '?': () => setHelpOpen((o) => !o),
    'Escape': () => { if (focusedCol !== null) setFocusedCol(null); else setHelpOpen(false) },
  })

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(visibleTables))
    } catch { /* ignore */ }
  }, [visibleTables])

  // Staggered reveal: track which col5 panel IDs are currently mounted.
  // Previously-visible panels stay mounted (no remount on sibling addition).
  // Newly visible panels are added COL5_REVEAL_BATCH per animation frame to
  // prevent blocking the main thread when "Mostrar todo" mounts all 16 at once.
  const [revealedIds, setRevealedIds] = useState(
    () => new Set(COLUMN5_TABLES.filter((t) => visibleTables[t.id]).map((t) => t.id))
  )

  useEffect(() => {
    // IDs that just became visible and are not yet mounted
    const toReveal = COLUMN5_TABLES
      .filter((t) => visibleTables[t.id])
      .map((t) => t.id)
      .filter((id) => !revealedIds.has(id))

    // Always sync: remove IDs that are no longer visible
    setRevealedIds((prev) => {
      const kept = new Set([...prev].filter((id) => !!visibleTables[id]))
      // If nothing new and nothing removed, return same reference to avoid re-render
      if (kept.size === prev.size && toReveal.length === 0) return prev
      return kept
    })

    if (toReveal.length === 0) return

    let cancelled = false
    let i = 0

    function step() {
      if (cancelled) return
      const chunk = toReveal.slice(i, i + COL5_REVEAL_BATCH)
      i += COL5_REVEAL_BATCH
      setRevealedIds((prev) => {
        const next = new Set(prev)
        chunk.forEach((id) => next.add(id))
        return next
      })
      if (i < toReveal.length) requestAnimationFrame(step)
    }

    requestAnimationFrame(step)
    return () => { cancelled = true }
  }, [visibleTables]) // eslint-disable-line react-hooks/exhaustive-deps

  // P1 fix (judgment-day round 2): stable `filterIds` predicate shared by ALL
  // 5 `DockableColumn`s (previously built inline and passed ONLY to column
  // 5), so a col5-native panel's `visibleTables`/`revealedIds` toggle is
  // honored REGARDLESS of which column it's currently docked in. Memoized on
  // `[visibleTables, revealedIds]` so its identity — and therefore each
  // column's `defs` `useMemo` — only changes when visibility actually changes.
  const col5PanelVisible = useMemo(
    () => (id: string) => !!visibleTables[id] && revealedIds.has(id),
    [visibleTables, revealedIds]
  )

  // C3 fix: `extraTop` was inline JSX re-created on every `TradingPage`
  // render, which defeated `DockableColumn`'s `memo` — column 5 re-rendered
  // on every unrelated parent render (e.g. header state, price ticks)
  // instead of only when its own scoped `placement` slice changed. Memoized
  // on the values it actually closes over.
  //
  // Round-2 polish (judgment-day I3 follow-up): the mode toggle + "Restablecer
  // diseño" reset used to be duplicated here (col5-local copies of the
  // controls now in the always-visible `Header.tsx`/`WorkspaceControls.tsx`),
  // producing two identical "Modo dock" buttons with the same aria-label
  // whenever column 5 was visible. The header is now the single source of
  // truth for both controls; column 5 keeps ONLY the `TableVisibilityPicker`
  // ("Tablas ⚙"), which is col5-specific and not redundant.
  const col5ExtraTop = useMemo(() => (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 8 }}>
      <TableVisibilityPicker visible={visibleTables} setVisible={setVisibleTables} />
    </div>
  ), [visibleTables, setVisibleTables])

  // H1 fix: `closestCenter` alone resolves `over` to whichever CENTER is
  // nearest, which for a whole-column droppable with few/short panels (or a
  // near-edge/empty-column drop) frequently loses to nothing (or the wrong
  // sibling), silently dropping the reorder/move. dnd-kit's own
  // multi-container collision recipe layers strategies: `pointerWithin` first
  // (most precise — the pointer must actually be over the target), falling
  // back to `rectIntersection` (bounding-box overlap, more forgiving for
  // small/fast drags), falling back to `closestCorners` (always resolves to
  // SOMETHING, so a drag never "loses" its `over` entirely).
  // I2 fix: `closestCorners` ALWAYS resolves to something (whichever
  // droppable's corner is nearest), so a drop with the pointer clearly
  // OUTSIDE the whole grid used to still land on the closest column and
  // move the panel — an out-of-bounds drop should cancel instead. Before
  // falling back to `closestCorners`, check whether the pointer is still
  // within the grid container's own bounding box; if it's outside the grid
  // entirely, return no collisions at all so `over` resolves to `null` and
  // `handleDragEnd`'s existing `if (!over) return` no-ops the drop.
  const collisionDetectionStrategy: CollisionDetection = (args) => {
    const pointerCollisions = pointerWithin(args)
    if (pointerCollisions.length > 0) return pointerCollisions
    const rectCollisions = rectIntersection(args)
    if (rectCollisions.length > 0) return rectCollisions

    const pointer = args.pointerCoordinates
    const grid = gridRef.current
    if (grid && isPointerOutsideRect(pointer, grid.getBoundingClientRect())) return []

    return closestCorners(args)
  }

  function handleDragStart(event: DragStartEvent) {
    setActiveDragId(String(event.active.id))
  }

  // H3 fix: the old handler committed a live cross-column `placement` reflow
  // on EVERY `onDragOver` frame (with `skipPersist`), which reparents the
  // dragged panel's real React subtree into a different column's JSX on each
  // hover — remounting heavy virtualized tables (DomTable, FootprintLiveTable,
  // AggressiveOrders, SignalsHistoryPanel) mid-drag and losing their
  // scroll/virtualization state. The fix (preferred option, see
  // apply-progress.md): render a lightweight `DragOverlay` clone that follows
  // the pointer (below) instead, and defer ALL placement mutation to
  // `onDragEnd` — the real panel subtree never moves until the drop is
  // final, so it is never remounted mid-drag.
  // C1: `handleDragEnd` is now a thin adapter — ALL the decision logic (which
  // column/index the active panel resolves to, and whether that resolves to
  // a same-column reorder vs. a cross-column move vs. a no-op) lives in the
  // exported, framework-free `resolveDragEndAction` (workspaceStore.ts),
  // directly unit-testable without dnd-kit. This handler only reads the
  // event, calls the resolver, and dispatches the ONE matching store action.
  function handleDragEnd(event: DragEndEvent) {
    setActiveDragId(null)
    const action = resolveDragEndEventAction(
      event,
      useWorkspaceStore.getState().placement,
      colVisible,
      effectiveFocusedCol,
    )
    if (!action) return

    if (action.type === 'reorder') {
      reorderInColumnAction(action.column, action.fromIndex, action.toIndex)
    } else {
      movePanelAction(action.panelId, action.column, action.index)
    }
  }

  function handleDragCancel() {
    setActiveDragId(null)
  }

  // Scroll al panel si la URL trae un hash (ej: /#panel-cvd desde AnalysisPage).
  // Si el hash apunta a una tabla de col5 que el usuario tiene oculta, la habilita
  // primero para que monte — así un deep-link compartido funciona aunque el receptor
  // la tenga apagada. Luego espera a que el nodo exista (montaje escalonado o panel
  // recién habilitado) reintentando hasta MAX_MS antes de scrollear.
  useEffect(() => {
    const hash = location.hash // ej: "#panel-cvd"
    if (!hash) return
    const panelId = hash.slice(1)

    // Revelar la columna contenedora si un preset la tiene oculta (no-op si ya visible).
    const col = columnForPanel(panelId, workspaceMode, useWorkspaceStore.getState().placement)
    if (col) useUiStore.getState().showColumn(col)

    // Si es un panel de col5 oculto, habilitarlo (no-op si ya está visible).
    const col5Match = COLUMN5_TABLES.find((t) => t.panelId === panelId)
    if (col5Match) {
      setVisibleTables((v) => (v[col5Match.id] ? v : { ...v, [col5Match.id]: true }))
    }

    let cancelled = false
    let elapsed = 0
    const RETRY_MS = 50
    const MAX_MS = 1500

    function focusPanel() {
      if (cancelled) return
      const el = document.getElementById(panelId)
      if (!el) {
        // El panel puede no haber montado aún (reveal escalonado o recién habilitado).
        elapsed += RETRY_MS
        if (elapsed >= MAX_MS) return
        setTimeout(focusPanel, RETRY_MS)
        return
      }

      // Paneles de col5 en modo fijo (el contenedor scrollable): scrollear
      // dentro de col5Ref. Cualquier otro caso (col1-4 fijo, o CUALQUIER
      // columna en modo dockable, donde las 5 columnas pueden crecer y
      // scrollear) usa `scrollIntoView` genérico (R12: deep-link a un panel
      // movido de columna sigue encontrándolo y scrolleando a él).
      const col5 = col5Ref.current
      if (col5 && col5.contains(el)) {
        const containerRect = col5.getBoundingClientRect()
        const elRect = el.getBoundingClientRect()
        const offset = elRect.top - containerRect.top + col5.scrollTop - 8
        col5.scrollTo({ top: offset, behavior: 'smooth' })
      } else {
        el.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'nearest' })
      }

      // Highlight breve del panel destino (funciona para cualquier panel).
      el.style.outline = '2px solid var(--color-focus-ring)'
      el.style.outlineOffset = '2px'
      el.style.borderRadius = '4px'
      el.style.transition = 'outline 0.3s ease'
      setTimeout(() => {
        el.style.outline = ''
        el.style.outlineOffset = ''
        el.style.borderRadius = ''
        el.style.transition = ''
      }, 1800)
    }

    const timer = setTimeout(focusPanel, 150)
    return () => { cancelled = true; clearTimeout(timer) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.hash])

  return (
    <>
      <div
        className="trading-layout-scroll"
        style={{
          height: '100%',
          overflowX: 'auto',
          overflowY: 'hidden',
        }}
      >
        <div
          ref={gridRef}
          className="responsive-grid"
          data-focused={effectiveFocusedCol ?? undefined}
          style={{
            height: '100%',
            display: 'grid',
            gridTemplateColumns,
            gap: '8px',
            padding: '8px',
            width: '100%',
            boxSizing: 'border-box',
          }}
        >
          {/*
            STAGE 2 GUARD: this branch must remain byte-identical — Stage 2's
            registry/placement widening feeds ONLY the dockable branch below.
            `workspaceMode === 'fixed'` (default) renders EXACTLY today's
            layout: columns 1-4 hardcoded, Column 5 rendered as the plain
            non-dockable list (no dnd — B1 fix: the Stage-1 col5-only dnd
            sub-branch that used to live here referenced a store API removed
            in Slice 2 and has been deleted entirely).
          */}
          {workspaceMode === 'fixed' && (
            <>
              {/* Columna 1 — Órdenes Agresivas + Percentiles Whale */}
              <div id="panel-aggressive" data-col="1" className="fixed-dashboard-column" style={{ overflow: 'hidden', height: '100%', width: '340px', display: colVisible[1] ? 'flex' : 'none', flexDirection: 'column', gap: '6px' }}>
                {/* Tabla grande: órdenes ≥ 0.01 BTC (crece para llenar espacio disponible) */}
                <div style={{ flex: '1 1 0', minHeight: 0, overflow: 'hidden' }}>
                  <ErrorBoundary name="Órdenes Agresivas">
                    <AggressiveOrders defaultThreshold={0.01} showSelector={true} title="ÓRDENES AGRESIVAS" storeKey="aggressiveOrders" />
                  </ErrorBoundary>
                </div>
                {/* Tabla pequeña: solo whales ≥ 1 BTC */}
                <div id="panel-whales" style={{ flex: '0 0 260px', overflow: 'hidden' }}>
                  <ErrorBoundary name="Whales ≥ 1 BTC">
                    <AggressiveOrders defaultThreshold={1.0} showSelector={false} title="WHALES ≥ 1 BTC" storeKey="whaleOrders" />
                  </ErrorBoundary>
                </div>
                {/* Panel de percentiles whale */}
                <IndicatorPanel id="panel-whale-pct" style={{ flex: '0 0 auto', overflow: 'hidden' }}>
                  <ErrorBoundary name="Whale Percentiles">
                    <WhalePercentiles />
                  </ErrorBoundary>
                </IndicatorPanel>
              </div>

              {/* Columna 2 — DOM + OB Depth */}
              <div data-col="2" className="fixed-dashboard-column" style={{ overflow: 'hidden', height: '100%', display: colVisible[2] ? 'flex' : 'none', flexDirection: 'column', gap: '8px', minWidth: '380px' }}>
                <div id="panel-dom" style={{ overflow: 'hidden', flex: '1 1 0', minHeight: 0 }}>
                  <ErrorBoundary name="DOM">
                    <DomTable />
                  </ErrorBoundary>
                </div>
                <div id="panel-obdepth" style={{ overflow: 'hidden', flex: '0 0 170px' }}>
                  <ErrorBoundary name="OB Depth">
                    <OBDepthTable />
                  </ErrorBoundary>
                </div>
              </div>

              {/* Columna 3 — Footprint Live (66%) + Passive Levels (34%) */}
              <div id="col-3-stack" data-col="3" className="fixed-dashboard-column" style={{
                display: colVisible[3] ? 'flex' : 'none',
                flexDirection: 'column',
                height: '100%',
                gap: '8px',
                overflow: 'hidden',
                minWidth: '400px',
              }}>
                <IndicatorPanel id="panel-footprint-live" style={{ flex: '1.2 1 66%', minHeight: '280px', overflow: 'hidden' }}>
                  <ErrorBoundary name="Live Footprint">
                    <FootprintLiveTable />
                  </ErrorBoundary>
                </IndicatorPanel>
                <div id="panel-passive-levels" style={{ flex: '0.8 1 34%', minHeight: '200px', overflow: 'hidden' }}>
                  <ErrorBoundary name="Passive Levels">
                    <DomPanel />
                  </ErrorBoundary>
                </div>
              </div>

              {/* Columna 4 — Señales Históricas + Volume Analysis + Trade Activity */}
              <div id="col-signals-stack" data-col="4" className="fixed-dashboard-column" style={{
                display: colVisible[4] ? 'flex' : 'none',
                flexDirection: 'column',
                height: '100%',
                gap: '8px',
                overflow: 'hidden',
                minWidth: '480px',
              }}>
                <div id="panel-signals" style={{ flex: 1, minHeight: 0, overflow: 'hidden' }}>
                  <ErrorBoundary name="Histórico de Señales">
                    <SignalsHistoryPanel />
                  </ErrorBoundary>
                </div>
                <IndicatorPanel id="panel-volume" style={{ flexShrink: 0, overflow: 'hidden' }}>
                  <ErrorBoundary name="Volume Analysis">
                    <VolumeAnalysisTable />
                  </ErrorBoundary>
                </IndicatorPanel>
                <IndicatorPanel id="panel-trades" style={{ flexShrink: 0, overflow: 'hidden' }}>
                  <ErrorBoundary name="Trade Activity">
                    <TradeActivityTable />
                  </ErrorBoundary>
                </IndicatorPanel>
              </div>

              {/* Columna 5 — Indicadores configurables por el usuario */}
              <div
                ref={col5Ref}
                data-col="5"
                className="indicator-column-container"
                style={{
                  display: colVisible[5] ? 'flex' : 'none',
                  flexDirection: 'column',
                  gap: '8px',
                  overflowY: 'auto',
                  overflowX: 'hidden',
                  minWidth: '760px',
                  width: '100%',
                  containerType: 'inline-size',
                  containerName: 'indicator-column',
                }}
              >
                {/* Round-2 polish (judgment-day I3 follow-up): the mode
                    toggle used to be duplicated here — removed, the
                    always-visible header (`Header.tsx`/`WorkspaceControls.tsx`)
                    is now the single reachable entry point in both fixed and
                    dockable mode, regardless of column 5 visibility. */}
                <TableVisibilityPicker visible={visibleTables} setVisible={setVisibleTables} />
                {COLUMN5_TABLES.filter(t => visibleTables[t.id] && revealedIds.has(t.id)).map(t => (
                  <Col5TableCell key={t.id} t={t} />
                ))}
              </div>
            </>
          )}

          {/*
            Stage 2 — complete cross-column dockable workspace: all 5
            columns rendered from ONE registry + placement, inside a single
            `DndContext` (dnd-kit multiple-containers) so a panel can be
            dragged between columns, not just reordered within one.
          */}
          {workspaceMode === 'dockable' && (
            <DndContext
              sensors={dockSensors}
              collisionDetection={collisionDetectionStrategy}
              onDragStart={handleDragStart}
              onDragEnd={handleDragEnd}
              onDragCancel={handleDragCancel}
            >
              {/*
                P1 fix (judgment-day round 2): `col5PanelVisible` is passed as
                `filterIds` to EVERY column, not just column 5 — a col5-native
                panel (one with a registry `id`) must honor its
                `visibleTables`/`revealedIds` toggle REGARDLESS of which
                column it currently lives in (Stage 2 lets it be dragged
                anywhere). `DockableColumn` already only applies `filterIds`
                to defs that DO have an `id` (`d.id === undefined ||
                filterIds(d.id)`), so column 1-4 NATIVE panels (no `id`) are
                never gated by this — only a RELOCATED col5 panel is. Net
                effect: unticking a relocated col5 panel hides it wherever it
                lives, and the "Tablas" picker count always matches reality.
              */}
              <DockableColumn column={1} minWidth="340px" filterIds={col5PanelVisible} focusedColumn={effectiveFocusedCol} />
              <DockableColumn column={2} minWidth="380px" filterIds={col5PanelVisible} focusedColumn={effectiveFocusedCol} />
              <DockableColumn column={3} minWidth="400px" filterIds={col5PanelVisible} focusedColumn={effectiveFocusedCol} />
              <DockableColumn column={4} minWidth="480px" filterIds={col5PanelVisible} focusedColumn={effectiveFocusedCol} />
              <DockableColumn
                column={5}
                minWidth="760px"
                filterIds={col5PanelVisible}
                extraTop={col5ExtraTop}
                focusedColumn={effectiveFocusedCol}
              />
              {/*
                H3 fix: a lightweight visual clone (label only — NOT the real
                heavy `PanelCell`/`Component`) rendered in dnd-kit's portalled
                `DragOverlay`, so the actual panel subtree is never reparented
                mid-drag (see `handleDragEnd`'s doc comment above).
              */}
              <DragOverlay>
                {activeDragId ? <DragOverlayGhost panelId={activeDragId} /> : null}
              </DragOverlay>
            </DndContext>
          )}
        </div>
      </div>

      <style>{`
        .fixed-dashboard-column {
          flex-shrink: 0;
        }

        /* Focus mode: una columna a pantalla completa, el resto oculto.
           Los !important son necesarios para ganarle a los estilos inline
           (width/minWidth/display) de cada wrapper de columna. */
        .responsive-grid[data-focused] {
          grid-template-columns: 1fr !important;
          min-width: 0 !important;
        }
        .responsive-grid[data-focused] > [data-col] {
          display: none !important;
        }
        .responsive-grid[data-focused="1"] > [data-col="1"],
        .responsive-grid[data-focused="2"] > [data-col="2"],
        .responsive-grid[data-focused="3"] > [data-col="3"],
        .responsive-grid[data-focused="4"] > [data-col="4"],
        .responsive-grid[data-focused="5"] > [data-col="5"] {
          display: flex !important;
          width: 100% !important;
          min-width: 0 !important;
        }

        .indicator-panel-shell {
          min-width: 0;
          width: 100%;
          overflow-x: auto;
          overflow-y: hidden;
        }

        .indicator-panel-shell--compact {
          min-width: 280px;
        }

        .indicator-panel-shell--wide {
          min-width: 340px;
        }

        .indicator-panel-shell--delta {
          min-width: 420px;
        }

        @container indicator-column (max-width: 1180px) {
          .indicator-row--triple {
            grid-template-columns: minmax(0, 1fr) !important;
          }
        }

        @container indicator-column (max-width: 1380px) {
          .indicator-row--pair {
            grid-template-columns: minmax(0, 1fr) !important;
          }

          .indicator-row--delta {
            min-height: 0 !important;
          }
        }
      `}</style>

      {effectiveFocusedCol !== null && (
        <div
          className="font-mono"
          style={{
            position: 'fixed',
            top: 70,
            left: '50%',
            transform: 'translateX(-50%)',
            zIndex: 100000,
            display: 'flex',
            alignItems: 'center',
            gap: 8,
            padding: '4px 12px',
            fontSize: '11px',
            color: 'var(--color-text)',
            background: 'var(--color-panel-alt)',
            border: '1px solid var(--color-focus-ring)',
            borderRadius: 6,
            boxShadow: '0 6px 20px rgba(0,0,0,0.6)',
          }}
        >
          <span>⛶ Foco: columna {effectiveFocusedCol}</span>
          <button
            type="button"
            onClick={() => setFocusedCol(null)}
            style={{ color: 'var(--color-text-secondary)', background: 'transparent', border: '1px solid var(--color-border)', borderRadius: 4, cursor: 'pointer', fontSize: '10px', padding: '1px 6px' }}
          >
            Esc / f para salir
          </button>
        </div>
      )}

      <HotkeysHelp open={helpOpen} onClose={() => setHelpOpen(false)} />
    </>
  )
}

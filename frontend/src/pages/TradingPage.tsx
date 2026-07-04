import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { DndContext, closestCenter, useSensor, useSensors, PointerSensor, KeyboardSensor, type DragEndEvent } from '@dnd-kit/core'
import { SortableContext, verticalListSortingStrategy, sortableKeyboardCoordinates } from '@dnd-kit/sortable'
import useHotkeys from '../hooks/useHotkeys'
import useUiStore from '../stores/uiStore'
import useWorkspaceStore, { reorderArray } from '../stores/workspaceStore'
import { COLUMN_TRACKS } from '../config/layoutPresets'
import { PANEL_REGISTRY } from '../config/panelRegistry'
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
const COLUMN5_TABLES = PANEL_REGISTRY

// Memoized wrapper so an unrelated parent re-render (e.g. header state) does not
// cascade into all 15 table components. `t` comes from the module-level constant
// so its reference is always stable — shallow comparison always short-circuits.
const Col5TableCell = memo(function Col5TableCell({ t }: { t: any }) {
  const Cmp = t.Component
  return (
    <div id={t.panelId} className={t.shell || undefined} style={{ flexShrink: 0 }}>
      <ErrorBoundary name={t.label}>
        <Cmp />
      </ErrorBoundary>
    </div>
  )
})

const DEFAULT_VISIBLE = { levels: true, vwap: true, vp: true, delta: true }
const STORAGE_KEY = 'rtb.column5.visibleTables.v2'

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
          background: '#0f1b2d',
          border: '1px solid #1e3a5f',
          borderRadius: 4,
          color: '#cbd5e1',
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
            background: '#0f1b2d',
            border: '1px solid #1e3a5f',
            borderRadius: 6,
            boxShadow: '0 8px 32px rgba(0,0,0,0.8)',
            padding: 10,
            fontFamily: 'monospace',
            fontSize: '0.72rem',
            color: '#cbd5e1',
          }}
        >
          <div style={{ display: 'flex', gap: 6, marginBottom: 8, flexWrap: 'wrap' }}>
            <button type="button" className="bg-border" onClick={showOnlyDefault} style={pickerBtn}>Solo default</button>
            <button type="button" className="bg-border" onClick={showAll} style={pickerBtn}>Mostrar todo</button>
            <button type="button" className="bg-border" onClick={hideAll} style={pickerBtn}>Ocultar todo</button>
          </div>
          {Object.entries(grouped).map(([group, items]) => (
            <div key={group} style={{ marginBottom: 8 }}>
              <div style={{ color: '#64748b', fontSize: '0.65rem', textTransform: 'uppercase', letterSpacing: 0.5, marginBottom: 4 }}>{group}</div>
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
  border: '1px solid #334155',
  borderRadius: 3,
  color: '#cbd5e1',
  cursor: 'pointer',
}

// Shared style for the Column 5 header controls (mode toggle + reset layout) —
// visually consistent with the adjacent `TableVisibilityPicker` trigger button.
const col5CtrlBtn = {
  fontFamily: 'monospace',
  fontSize: '0.72rem',
  padding: '4px 10px',
  background: '#0f1b2d',
  border: '1px solid #1e3a5f',
  borderRadius: 4,
  color: '#cbd5e1',
  cursor: 'pointer',
}

// F2: the only UI entry point to enable/disable the dockable Column 5
// workspace (drag-reorder + resize). Rendered in BOTH fixed and dockable mode
// so it doubles as the toggle in either direction.
function WorkspaceModeToggleButton() {
  const workspaceMode = useUiStore((s) => s.workspaceMode)
  const toggleWorkspaceMode = useUiStore((s) => s.toggleWorkspaceMode)
  const isDockable = workspaceMode === 'dockable'
  return (
    <button
      type="button"
      onClick={toggleWorkspaceMode}
      title={isDockable ? 'Volver al layout fijo de la Columna 5' : 'Habilitar reordenar y redimensionar paneles en la Columna 5'}
      aria-label={isDockable ? 'Cambiar a modo fijo' : 'Cambiar a modo dock'}
      style={col5CtrlBtn}
    >
      {isDockable ? 'Modo fijo' : 'Modo dock'}
    </button>
  )
}

// Number of col5 panels to reveal per animation frame when newly visible panels appear.
// At 3 per frame (~16ms each) all 15 panels mount within ~5 frames (~83ms), well
// before the 150ms deep-link scroll timeout, so document.getElementById(panelId)
// is always present when the scroll fires.
const COL5_REVEAL_BATCH = 3

// Mapa panelId → columna del dashboard (para revelar la columna en deep-links).
const PANEL_TO_COLUMN = {
  'panel-aggressive': 1,
  'panel-dom': 2, 'panel-obdepth': 2,
  'panel-footprint-live': 3, 'panel-passive-levels': 3,
  'panel-signals': 4, 'panel-volume': 4, 'panel-trades': 4,
}
function columnForPanel(panelId) {
  if (PANEL_TO_COLUMN[panelId]) return PANEL_TO_COLUMN[panelId]
  // Los paneles de col5 viven en COLUMN5_TABLES.
  if (COLUMN5_TABLES.some((t) => t.panelId === panelId)) return 5
  return null
}

// Resalta brevemente una columna del dashboard y la trae a la vista (scroll
// horizontal del layout). Reutiliza el mismo highlight que el deep-link de hash.
function focusColumn(n) {
  const el = document.querySelector(`[data-col="${n}"]`) as HTMLElement | null
  if (!el) return
  el.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' })
  el.style.outline = '2px solid #3b82f6'
  el.style.outlineOffset = '-2px'
  el.style.transition = 'outline 0.3s ease'
  setTimeout(() => {
    el.style.outline = ''
    el.style.outlineOffset = ''
    el.style.transition = ''
  }, 1200)
}

export default function TradingPage() {
  const location = useLocation()
  const col5Ref = useRef(null)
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
  const toggleWorkspaceMode = useUiStore((s) => s.toggleWorkspaceMode)
  const workspaceOrder = useWorkspaceStore((s) => s.order)
  const reorderWorkspace = useWorkspaceStore((s) => s.reorder)
  const resetWorkspace = useWorkspaceStore((s) => s.reset)

  // dnd-kit sensors: pointer (mouse/touch drag) + keyboard (F8 — the drag
  // handle is a focusable <button>, so Tab + arrow keys / space must be able
  // to reorder too, not just pointer drag).
  const col5DndSensors = useSensors(
    useSensor(PointerSensor),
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
  // prevent blocking the main thread when "Mostrar todo" mounts all 15 at once.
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

  // Dockable mode only: visible+revealed col5 panels, sorted by workspaceStore's
  // persisted order. Visibility (colVisible/visibleTables) is still the source
  // of truth for WHICH panels render — order/size only layer on top. Hidden or
  // unknown panelIds are simply absent from this list (R7: hidden table stays
  // out of the reorder surface; re-showing it restores its last known/default
  // position because workspaceOrder still holds it).
  const dockableCol5Panels = useMemo(() => {
    if (workspaceMode !== 'dockable') return []
    const visible = COLUMN5_TABLES.filter((t) => visibleTables[t.id] && revealedIds.has(t.id))
    const byPanelId = new Map(visible.map((t) => [t.panelId, t]))
    return workspaceOrder
      .map((panelId) => byPanelId.get(panelId))
      .filter((t): t is (typeof visible)[number] => t !== undefined)
  }, [workspaceMode, visibleTables, revealedIds, workspaceOrder])

  // F5: the drag surface only shows the VISIBLE subsequence
  // (`dockableCol5Panels`), so indices must be computed against that
  // subsequence — not the full persisted `workspaceOrder` — otherwise a
  // hidden panel sitting between two visible ones would get displaced by
  // reorderArray's splice (its index shifts even though the user never saw
  // or dragged it). Reorder the visible subsequence, then splice the result
  // back into the full order in-place (hidden ids keep their absolute slot),
  // honoring "hidden panel restores its last known position" (R7).
  function handleCol5DragEnd(event: DragEndEvent) {
    const { active, over } = event
    if (!over || active.id === over.id) return

    const visibleIds = dockableCol5Panels.map((t) => t.panelId)
    const activeId = String(active.id)
    const overId = String(over.id)
    const visFrom = visibleIds.indexOf(activeId)
    const visTo = visibleIds.indexOf(overId)
    if (visFrom === -1 || visTo === -1) return

    const reorderedVisible = reorderArray(visibleIds, visFrom, visTo)
    let visIdx = 0
    const nextOrder = workspaceOrder.map((id) =>
      visibleIds.includes(id) ? reorderedVisible[visIdx++] : id
    )
    reorderWorkspace(nextOrder)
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
    const col = columnForPanel(panelId)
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

      // Paneles de col5 (el contenedor scrollable): scrollear dentro de col5Ref.
      // Paneles de col1-col4 (overflow:hidden): solo hacer highlight visual.
      const col5 = col5Ref.current
      if (col5 && col5.contains(el)) {
        const containerRect = col5.getBoundingClientRect()
        const elRect = el.getBoundingClientRect()
        const offset = elRect.top - containerRect.top + col5.scrollTop - 8
        col5.scrollTo({ top: offset, behavior: 'smooth' })
      }

      // Highlight breve del panel destino (funciona para cualquier panel).
      el.style.outline = '2px solid #3b82f6'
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
          {/* Columna 1 — Órdenes Agresivas + Percentiles Whale */}
          <div id="panel-aggressive" data-col="1" className="fixed-dashboard-column" style={{ overflow: 'hidden', height: '100%', width: '340px', display: colVisible[1] ? 'flex' : 'none', flexDirection: 'column', gap: '6px' }}>
            {/* Tabla grande: órdenes ≥ 0.01 BTC (crece para llenar espacio disponible) */}
            <div style={{ flex: '1 1 0', minHeight: 0, overflow: 'hidden' }}>
              <ErrorBoundary name="Órdenes Agresivas">
                <AggressiveOrders defaultThreshold={0.01} showSelector={true} title="ÓRDENES AGRESIVAS" storeKey="aggressiveOrders" />
              </ErrorBoundary>
            </div>
            {/* Tabla pequeña: solo whales ≥ 1 BTC */}
            <div style={{ flex: '0 0 260px', overflow: 'hidden' }}>
              <ErrorBoundary name="Whales ≥ 1 BTC">
                <AggressiveOrders defaultThreshold={1.0} showSelector={false} title="WHALES ≥ 1 BTC" storeKey="whaleOrders" />
              </ErrorBoundary>
            </div>
            {/* Panel de percentiles whale */}
            <div style={{ flex: '0 0 auto', overflow: 'hidden' }}>
              <ErrorBoundary name="Whale Percentiles">
                <WhalePercentiles />
              </ErrorBoundary>
            </div>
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
            <div id="panel-footprint-live" style={{ flex: '1.2 1 66%', minHeight: '280px', overflow: 'hidden' }}>
              <ErrorBoundary name="Live Footprint">
                <FootprintLiveTable />
              </ErrorBoundary>
            </div>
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
            <div id="panel-volume" style={{ flexShrink: 0, overflow: 'hidden' }}>
              <ErrorBoundary name="Volume Analysis">
                <VolumeAnalysisTable />
              </ErrorBoundary>
            </div>
            <div id="panel-trades" style={{ flexShrink: 0, overflow: 'hidden' }}>
              <ErrorBoundary name="Trade Activity">
                <TradeActivityTable />
              </ErrorBoundary>
            </div>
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
            {workspaceMode === 'dockable' ? (
              <>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 8 }}>
                  <WorkspaceModeToggleButton />
                  <button
                    type="button"
                    onClick={() => resetWorkspace()}
                    title="Restablecer orden y tamaño de los paneles a los valores por defecto"
                    style={{ ...col5CtrlBtn, marginTop: '4px' }}
                  >
                    Restablecer diseño
                  </button>
                  <TableVisibilityPicker visible={visibleTables} setVisible={setVisibleTables} />
                </div>
                <DndContext sensors={col5DndSensors} collisionDetection={closestCenter} onDragEnd={handleCol5DragEnd}>
                  <SortableContext items={dockableCol5Panels.map((t) => t.panelId)} strategy={verticalListSortingStrategy}>
                    {dockableCol5Panels.map((t) => (
                      <PanelShell key={t.id} panelId={t.panelId}>
                        <Col5TableCell t={t} />
                      </PanelShell>
                    ))}
                  </SortableContext>
                </DndContext>
              </>
            ) : (
              <>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 8, padding: '4px 2px 0 2px' }}>
                  <WorkspaceModeToggleButton />
                </div>
                <TableVisibilityPicker visible={visibleTables} setVisible={setVisibleTables} />
                {COLUMN5_TABLES.filter(t => visibleTables[t.id] && revealedIds.has(t.id)).map(t => (
                  <Col5TableCell key={t.id} t={t} />
                ))}
              </>
            )}
          </div>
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

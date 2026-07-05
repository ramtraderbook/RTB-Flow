/**
 * PanelShell.tsx — sortable + (sizing-aware) resizable wrapper for a
 * dockable panel, any column 1-5.
 *
 * Only mounted in `workspaceMode === 'dockable'` (see TradingPage.tsx) —
 * `fixed` mode renders panels bare, with zero wrapper/behavior change.
 *
 * - Drag: `useSortable` (dnd-kit) drives reorder AND cross-column move; the
 *   CSS `transform`/`transition` are applied via `CSS.Transform.toString`
 *   (no re-mount — heavy virtualized tables like DomTable/AggressiveOrders/
 *   FootprintLiveTable/SignalsHistoryPanel keep their scroll state/instance
 *   across a drag). The drag handle is the only interactive affordance —
 *   the panel content itself stays inert during drag.
 * - Resize (Stage 2: `sizing`-aware, see `panelRegistry.ts`): the handle is
 *   only rendered for a `'grow'`-sizing panel; `'fixed'`-sizing panels (e.g.
 *   OB Depth, Volume Analysis, Trade Activity, Whale Percentiles) render at
 *   their natural/intrinsic height with no resize affordance at all. A
 *   bottom-edge pointer handle tracks height locally in a ref during
 *   `pointermove` and persists ONLY on `pointerup` (per design: never
 *   per-pointermove, avoids write/render storms). The in-progress height is
 *   also mirrored into local state purely to drive the visual re-render
 *   during the drag; on commit (`pointerup`) or abort (`pointercancel`) the
 *   local live value is cleared so the rendered height always falls back to
 *   the store (`savedHeight`) — this is what makes "Reset layout" reliably
 *   reset a panel that was resized earlier in the same session.
 * - Docked default height (Stage 2): a `'grow'` panel with no saved size
 *   falls back to its registry `minHeight` (DOM/footprint panels declare
 *   `280`) or `DEFAULT_DOCK` (~360) otherwise, so newly-moved panels don't
 *   render collapsed. `'fixed'`-sizing panels never get a height override.
 * - Height read: a per-panelId selector (`s.placement[panelId]?.size?.height`)
 *   so resizing one panel does not re-render its siblings.
 */
import { useLayoutEffect, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode, type UIEvent as ReactUIEvent } from 'react'
import { useSortable } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import useWorkspaceStore, { MIN, MAX } from '../../stores/workspaceStore'
import { PANEL_REGISTRY, type SizingKind } from '../../config/panelRegistry'
import useStore from '../../hooks/useStore'

/** Default docked height for a `'grow'` panel with no `minHeight` and no saved size. */
export const DEFAULT_DOCK = 360

/**
 * R2 mitigation (judgment-day round 3, KNOWN LIMITATION — see
 * jd-round3-fixes.md): a cross-column drop reparents `PanelShell`'s subtree
 * into a DIFFERENT column's JSX, which React treats as an unmount + fresh
 * mount (no `key` continuity across column boundaries), losing any local
 * scroll position. A full remount-free rearchitecture (single flat
 * container, no per-column `SortableContext`) is HIGH RISK and out of scope
 * for a surgical fix.
 *
 * This module-level map is the best-effort mitigation instead: it tracks
 * EVERY `PanelShell`'s own content-wrapper `scrollTop`, keyed by `panelId`,
 * continuously (not just at drag-end) — so whichever value was last recorded
 * survives the unmount, and the FRESH instance restores it on mount. This
 * only covers `PanelShell`'s own wrapper (`overflowY: 'auto'`, see below) —
 * a panel that manages its OWN nested scroll container internally (e.g. the
 * virtualized row list inside `AggressiveOrders`/`DomTable`) is NOT reached
 * by this map; restoring THOSE would need per-component wiring, which is
 * explicitly out of scope here (documented limitation, not silently
 * dropped).
 */
const panelScrollPositions = new Map<string, number>()

interface PanelShellProps {
  panelId: string
  children: ReactNode
}

function registryEntry(panelId: string) {
  return PANEL_REGISTRY.find((p) => p.panelId === panelId)
}

export default function PanelShell({ panelId, children }: PanelShellProps) {
  const {
    attributes,
    listeners,
    setNodeRef,
    transform,
    transition,
    isDragging,
  } = useSortable({ id: panelId })

  const def = registryEntry(panelId)
  // Defensive default: an unregistered panelId (e.g. a standalone unit test)
  // is treated as resizable, matching Stage 1's behavior (all panels resizable).
  const sizing: SizingKind = def?.sizing ?? 'grow'
  const minHeight = def?.minHeight

  // C2 fix: aria-labels used the raw `panelId` (e.g. "panel-dom") — use the
  // human-readable registry label ("DOM") instead, falling back to the raw
  // id for an unregistered panel (matches the defensive fallbacks above).
  const a11yLabel = def?.label ?? panelId

  const savedHeight = useWorkspaceStore((s) => s.placement[panelId]?.size?.height)
  const setSize = useWorkspaceStore((s) => s.setSize)

  // S3 fix (judgment-day round 3): style guide rule ("Si WS desconectado ->
  // datos con opacity reducida") was only applied ad hoc, per-component
  // (e.g. `PassiveLevelsTable`'s own `stale` opacity) — a dockable panel's
  // shell had no equivalent. This is the MINIMAL consistent version: the
  // shared content wrapper reduces opacity off the SAME global WS
  // `connected` flag `Header.tsx` already uses for its LIVE/OFFLINE status,
  // for every dockable panel uniformly. A true per-panel/per-indicator
  // staleness signal (mirroring each table's own freshness tracking) would
  // need per-indicator wiring through `PanelShell` — deferred as out of
  // scope for a surgical fix (see jd-round3-fixes.md).
  const connected = useStore((s) => s.connected)

  const containerRef = useRef<HTMLDivElement | null>(null)
  const contentRef = useRef<HTMLDivElement | null>(null)
  const dragStateRef = useRef<{ startY: number; startHeight: number; lastHeight: number } | null>(null)

  // R2 mitigation: restore this panel's last known scroll position (if any
  // was recorded, from THIS mount or a previous one before a cross-column
  // move remounted it) right after mount, before paint (`useLayoutEffect`
  // avoids a visible scroll-to-top flash).
  useLayoutEffect(() => {
    const el = contentRef.current
    const saved = panelScrollPositions.get(panelId)
    if (el && saved !== undefined) el.scrollTop = saved
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [panelId])

  function onContentScroll(e: ReactUIEvent<HTMLDivElement>) {
    panelScrollPositions.set(panelId, e.currentTarget.scrollTop)
  }

  const [liveHeight, setLiveHeight] = useState<number | null>(null)
  // S2 fix (judgment-day round 3): the resize handle's hover highlight used
  // to be driven by directly mutating `e.currentTarget.style.background` on
  // `onMouseEnter`/`onMouseLeave` — a fast resize drag that slides the
  // pointer off the (6px-tall) handle mid-drag fires `onMouseLeave` and
  // clears the highlight even though the resize is still active. Track hover
  // as React state instead, and OR it with "a resize is currently in
  // progress" (`liveHeight !== null`) so the highlight stays lit for the
  // whole drag regardless of where the pointer wanders.
  const [resizeHover, setResizeHover] = useState(false)

  const style = {
    transform: CSS.Transform.toString(transform),
    transition,
    opacity: isDragging ? 0.5 : 1,
  }

  const dockedDefault = sizing === 'grow' ? (minHeight ?? DEFAULT_DOCK) : undefined
  const height = sizing === 'grow' ? (liveHeight ?? savedHeight ?? dockedDefault) : undefined

  function onResizePointerDown(e: ReactPointerEvent<HTMLDivElement>) {
    e.preventDefault()
    const el = containerRef.current
    const startHeight = el?.getBoundingClientRect().height ?? MIN
    dragStateRef.current = { startY: e.clientY, startHeight, lastHeight: startHeight }
    // jsdom (test env) does not implement pointer capture — guard defensively
    // rather than assume browser support.
    try {
      e.currentTarget.setPointerCapture(e.pointerId)
    } catch { /* ignore — not supported in this environment */ }
  }

  function onResizePointerMove(e: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragStateRef.current
    // Only act while an active resize is in progress AND the primary button
    // is still down — guards against a stray pointermove firing after a
    // cancelled/lost drag (e.g. hover after pointercancel) silently resizing.
    if (!drag || e.buttons !== 1) return
    const delta = e.clientY - drag.startY
    const next = Math.min(MAX, Math.max(MIN, drag.startHeight + delta))
    drag.lastHeight = next
    setLiveHeight(next)
  }

  function onResizePointerUp(e: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragStateRef.current
    if (!drag) return
    dragStateRef.current = null
    try {
      e.currentTarget.releasePointerCapture(e.pointerId)
    } catch { /* ignore — capture may already be released */ }
    // Only persist when the pointer actually moved — a plain click on the
    // resize handle (no drag) must not write a size to the store.
    if (drag.lastHeight !== drag.startHeight) {
      setSize(panelId, drag.lastHeight)
    }
    // Clear the local live value so future renders derive height from the
    // store (savedHeight) — otherwise "Reset layout" would not visibly
    // reset a panel resized this session (F1).
    setLiveHeight(null)
  }

  function onResizePointerCancel(e: ReactPointerEvent<HTMLDivElement>) {
    if (!dragStateRef.current) return
    dragStateRef.current = null
    try {
      e.currentTarget.releasePointerCapture(e.pointerId)
    } catch { /* ignore — capture may already be released */ }
    // Abort: do NOT persist a partial value, just fall back to the store.
    setLiveHeight(null)
  }

  return (
    <div
      ref={(node) => {
        setNodeRef(node)
        containerRef.current = node
      }}
      style={{
        ...style,
        display: 'flex',
        flexDirection: 'column',
        border: '1px solid var(--color-border)',
        borderRadius: 4,
        background: 'var(--color-panel)',
        overflow: 'hidden',
        ...(height != null ? { height, flexShrink: 0 } : {}),
      }}
      data-panel-shell={panelId}
    >
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'flex-end',
          padding: '2px 4px',
          flexShrink: 0,
          background: 'var(--color-panel)',
          borderBottom: '1px solid var(--color-border)',
        }}
      >
        <button
          type="button"
          aria-label={`Arrastrar para reordenar ${a11yLabel}`}
          title="Arrastrar para reordenar"
          data-drag-handle={panelId}
          {...attributes}
          {...listeners}
          style={{
            cursor: 'grab',
            background: 'transparent',
            border: 'none',
            color: 'var(--color-text-secondary)',
            fontSize: '12px',
            lineHeight: 1,
            padding: '2px 6px',
          }}
        >
          ⠿
        </button>
      </div>

      {/*
        overflowX left to the wrapped content (e.g. Col5TableCell's own
        `.indicator-panel-shell` already handles horizontal overflow) — only
        overflowY is owned here. Avoids a nested double-scrollbar (F7) while
        still letting a resized (shorter) panel scroll vertically.
      */}
      <div
        ref={contentRef}
        onScroll={onContentScroll}
        style={{ flex: 1, minHeight: 0, overflowY: 'auto', overflowX: 'hidden', opacity: connected ? 1 : 0.55, transition: 'opacity 0.3s ease' }}
      >
        {children}
      </div>

      {sizing === 'grow' && (
        <div
          role="separator"
          aria-orientation="horizontal"
          aria-label={`Redimensionar panel ${a11yLabel}`}
          title="Arrastrar para redimensionar"
          data-resize-handle={panelId}
          onPointerDown={onResizePointerDown}
          onPointerMove={onResizePointerMove}
          onPointerUp={onResizePointerUp}
          onPointerCancel={onResizePointerCancel}
          onMouseEnter={() => setResizeHover(true)}
          onMouseLeave={() => setResizeHover(false)}
          style={{
            height: 6,
            flexShrink: 0,
            cursor: 'ns-resize',
            background: (resizeHover || liveHeight !== null) ? 'var(--color-focus-ring)' : 'var(--color-border)',
            touchAction: 'none',
          }}
        />
      )}
    </div>
  )
}

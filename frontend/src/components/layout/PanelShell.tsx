/**
 * PanelShell.tsx — sortable + resizable wrapper for a Column 5 panel.
 *
 * Only mounted in `workspaceMode === 'dockable'` (see TradingPage.tsx) —
 * `fixed` mode renders panels bare, with zero wrapper/behavior change.
 *
 * - Drag: `useSortable` (dnd-kit) drives reorder; the CSS `transform`/
 *   `transition` are applied via `CSS.Transform.toString` (no re-mount, the
 *   drag handle is the only interactive affordance — the panel content
 *   itself stays inert during drag).
 * - Resize: a bottom-edge pointer handle tracks height locally in a ref
 *   during `pointermove` and persists ONLY on `pointerup` (per design: never
 *   per-pointermove, avoids write/render storms). The in-progress height is
 *   also mirrored into local state purely to drive the visual re-render
 *   during the drag; on commit (`pointerup`) or abort (`pointercancel`) the
 *   local live value is cleared so the rendered height always falls back to
 *   the store (`savedHeight`) — this is what makes "Reset layout" reliably
 *   reset a panel that was resized earlier in the same session.
 * - Height read: a per-panelId selector (`s.sizes[panelId]?.height`) so
 *   resizing one panel does not re-render its siblings.
 */
import { useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react'
import { useSortable } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import useWorkspaceStore, { MIN, MAX } from '../../stores/workspaceStore'

interface PanelShellProps {
  panelId: string
  children: ReactNode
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

  const savedHeight = useWorkspaceStore((s) => s.sizes[panelId]?.height)
  const setSize = useWorkspaceStore((s) => s.setSize)

  const containerRef = useRef<HTMLDivElement | null>(null)
  const dragStateRef = useRef<{ startY: number; startHeight: number; lastHeight: number } | null>(null)
  const [liveHeight, setLiveHeight] = useState<number | null>(null)

  const style = {
    transform: CSS.Transform.toString(transform),
    transition,
    opacity: isDragging ? 0.5 : 1,
  }

  const height = liveHeight ?? savedHeight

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
          aria-label={`Arrastrar para reordenar ${panelId}`}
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
      <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', overflowX: 'hidden' }}>
        {children}
      </div>

      <div
        role="separator"
        aria-orientation="horizontal"
        aria-label={`Redimensionar panel ${panelId}`}
        title="Arrastrar para redimensionar"
        data-resize-handle={panelId}
        onPointerDown={onResizePointerDown}
        onPointerMove={onResizePointerMove}
        onPointerUp={onResizePointerUp}
        onPointerCancel={onResizePointerCancel}
        style={{
          height: 6,
          flexShrink: 0,
          cursor: 'ns-resize',
          background: 'var(--color-border)',
          touchAction: 'none',
        }}
        onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--color-focus-ring)' }}
        onMouseLeave={(e) => { e.currentTarget.style.background = 'var(--color-border)' }}
      />
    </div>
  )
}

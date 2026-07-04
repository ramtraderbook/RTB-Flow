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
 *   per-pointermove, avoids write/render storms).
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
  const dragStateRef = useRef<{ startY: number; startHeight: number } | null>(null)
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
    dragStateRef.current = { startY: e.clientY, startHeight }
    e.currentTarget.setPointerCapture(e.pointerId)
  }

  function onResizePointerMove(e: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragStateRef.current
    if (!drag) return
    const delta = e.clientY - drag.startY
    const next = Math.min(MAX, Math.max(MIN, drag.startHeight + delta))
    setLiveHeight(next)
  }

  function onResizePointerUp(e: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragStateRef.current
    if (!drag) return
    dragStateRef.current = null
    e.currentTarget.releasePointerCapture(e.pointerId)
    if (liveHeight !== null) setSize(panelId, liveHeight)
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
          aria-label={`Drag handle for ${panelId}`}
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

      <div style={{ flex: 1, minHeight: 0, overflow: 'auto' }}>
        {children}
      </div>

      <div
        role="separator"
        aria-orientation="horizontal"
        aria-label={`Resize handle for ${panelId}`}
        data-resize-handle={panelId}
        onPointerDown={onResizePointerDown}
        onPointerMove={onResizePointerMove}
        onPointerUp={onResizePointerUp}
        style={{
          height: 6,
          flexShrink: 0,
          cursor: 'ns-resize',
          background: 'var(--color-border)',
        }}
        onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--color-focus-ring)' }}
        onMouseLeave={(e) => { e.currentTarget.style.background = 'var(--color-border)' }}
      />
    </div>
  )
}

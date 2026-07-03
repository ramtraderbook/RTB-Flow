/**
 * NautilusLivePage — host page for the Nautilus live engine monitor.
 *
 * When only one session (or zero per-session nodes) is present, the layout
 * is identical to before: just the NautilusLivePanel occupying the full area
 * (backward-compat with the existing single-session API flow).
 *
 * When two or more sessions are discovered, a SessionSelector appears above the
 * detail panel so the operator can switch between running strategy nodes.
 *
 * Session discovery uses useNautilusSessions which polls
 * GET /api/nautilus/live/sessions every 500ms (throttled to ≤4 re-renders/s).
 */
import { useState, useEffect } from 'react'
import NautilusLivePanel from '../components/nautilus/NautilusLivePanel'
import SessionSelector from '../components/nautilus/SessionSelector'
import useNautilusSessions from '../hooks/useNautilusSessions'

export default function NautilusLivePage() {
  const { sessions, isLoading } = useNautilusSessions()
  const [selectedId, setSelectedId] = useState(null)

  // Auto-select: when there is exactly one session auto-select it. When a
  // previously-selected session disappears (e.g. node stopped and file removed),
  // fall back to whatever remains. When selectedId is null, NautilusLivePanel
  // uses the legacy WS hook (null sessionId → backward-compat).
  useEffect(() => {
    if (sessions.length === 0) {
      // No sessions yet — keep selectedId as null so panel shows legacy WS feed
      return
    }
    if (selectedId === null) {
      // Pick the first running session, or just the first one
      const running = sessions.find((s) => s.status === 'running')
      setSelectedId((running ?? sessions[0]).session_id)
      return
    }
    // If the selected session has disappeared, re-select
    const still = sessions.find((s) => s.session_id === selectedId)
    if (!still) {
      const running = sessions.find((s) => s.status === 'running')
      setSelectedId(running ? running.session_id : sessions[0].session_id)
    }
  }, [sessions, selectedId])

  // Only show the selector when there are ≥2 sessions (single-session behaves
  // exactly like before — no visual change for the operator).
  const showSelector = sessions.length >= 2

  // Determine the sessionId to pass to the panel.
  //
  // Route to the per-session REST hook whenever the effective selected session
  // is a real per-session (supervised) node, regardless of whether the
  // selector is currently shown.  This fixes the single-node case: when
  // exactly one non-_legacy session is discovered, panelSessionId must be
  // that session's id so the panel polls /sessions/<id>/state instead of
  // falling through to the legacy singleton snapshot (which is empty for a
  // supervised node that writes to logs/sessions/<id>/).
  //
  // null        → panel uses legacy WS hook (zero sessions, or _legacy)
  // "<real-id>" → panel polls /sessions/<id>/state
  const panelSessionId = (selectedId && selectedId !== '_legacy') ? selectedId : null

  // FIX 5 (R4 #7): App.tsx sets `overflow: 'hidden'` on the <main> wrapper
  // shared by all pages (other pages rely on that clip). This page's content
  // can be taller than the viewport, so we give this page's own root a
  // scrollable region instead of touching the global wrapper.
  return (
    <div style={{ height: '100%', overflowY: 'auto' }}>
      {showSelector && (
        <SessionSelector
          sessions={sessions}
          selectedId={selectedId}
          onSelect={setSelectedId}
          isLoading={isLoading}
        />
      )}
      <NautilusLivePanel sessionId={panelSessionId} />
    </div>
  )
}

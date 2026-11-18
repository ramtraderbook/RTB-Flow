/**
 * useNautilusSessionState — REST polling hook for a single per-session snapshot.
 *
 * Polls GET /api/nautilus/live/sessions/{sessionId}/state every 500ms.
 * Throttles React state updates to 4fps (250ms) to match the live WS hook cadence.
 * When sessionId is null, returns { state: null, isConnected: false } immediately.
 *
 * Returns: { state, isConnected }
 *   state        — latest snapshot dict, or null when offline/not-yet-polled
 *   isConnected  — true once the first successful fetch has returned
 *
 * Options:
 *   keepOffline — when true, snapshots with status === 'offline' are still
 *                 exposed as `state` (instead of being nulled to a waiting
 *                 placeholder). Needed by callers that read fields from a
 *                 STOPPED session's persisted snapshot (e.g. trade_history in
 *                 PaperSessionPicker) — see JD R3 FIX 1. Default false
 *                 preserves the original live-panel behaviour (offline ==
 *                 null placeholder).
 */
import { useState, useEffect, useRef, useCallback } from 'react'
import { LAB_API_BASE as BASE_URL } from '../config/endpoints'

const POLL_MS = 500
const THROTTLE_MS = 250  // max 4 updates/s

export interface UseNautilusSessionStateResult {
  state: any | null
  isConnected: boolean
}

export interface UseNautilusSessionStateOptions {
  keepOffline?: boolean
}

export default function useNautilusSessionState(
  sessionId: string | null,
  { keepOffline = false }: UseNautilusSessionStateOptions = {},
): UseNautilusSessionStateResult {
  const [state, setState] = useState<any | null>(null)
  const [isConnected, setIsConnected] = useState(false)

  const mountedRef = useRef(true)
  const lastUpdateRef = useRef(0)
  const pendingRef = useRef<any | null>(null)
  const throttleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const flushPending = useCallback(() => {
    if (pendingRef.current !== null && mountedRef.current) {
      setState(pendingRef.current)
      pendingRef.current = null
    }
    throttleTimer.current = null
    lastUpdateRef.current = Date.now()
  }, [])

  const applySnapshot = useCallback((snapshot: any) => {
    if (!mountedRef.current) return

    // Treat offline/absent as null so the live panel shows the waiting
    // placeholder — unless the caller explicitly opted in to keep offline
    // snapshots (keepOffline), e.g. to read a stopped session's persisted
    // trade_history.
    const nextState = snapshot && (keepOffline || snapshot.status !== 'offline') ? snapshot : null

    const now = Date.now()
    const elapsed = now - lastUpdateRef.current

    if (elapsed >= THROTTLE_MS) {
      lastUpdateRef.current = now
      pendingRef.current = null
      if (throttleTimer.current) {
        clearTimeout(throttleTimer.current)
        throttleTimer.current = null
      }
      setState(nextState)
    } else {
      pendingRef.current = nextState
      if (!throttleTimer.current) {
        throttleTimer.current = setTimeout(flushPending, THROTTLE_MS - elapsed)
      }
    }
  }, [flushPending, keepOffline])

  useEffect(() => {
    // Per-effect cancellation flag.  Each effect instance gets its own `active`
    // so that an in-flight fetch started for session A cannot apply its result
    // after the effect has been cleaned up and a new effect for session B has
    // already started.  The shared `mountedRef` is kept only as a secondary
    // guard inside `applySnapshot` / `flushPending` to prevent setState after
    // full component unmount — it is NOT relied upon here for the session-switch
    // race because cleanup sets it false then the new effect immediately resets
    // it to true, allowing the stale fetch to slip through.
    let active = true

    // No sessionId → reset to offline immediately
    if (!sessionId) {
      queueMicrotask(() => {
        setState(null)
        setIsConnected(false)
      })
      return () => { active = false }
    }

    let intervalId: ReturnType<typeof setInterval> | null = null

    const fetchState = async () => {
      try {
        const resp = await fetch(
          `${BASE_URL}/api/nautilus/live/sessions/${encodeURIComponent(sessionId)}/state`,
        )
        if (!active) return
        if (resp.ok) {
          const data = await resp.json()
          if (!active) return
          setIsConnected(true)
          applySnapshot(data)
        } else {
          if (!active) return
          setIsConnected(false)
          applySnapshot(null)
        }
      } catch {
        if (active) {
          setIsConnected(false)
          applySnapshot(null)
        }
      }
    }

    fetchState()
    intervalId = setInterval(fetchState, POLL_MS)

    return () => {
      active = false
      if (intervalId) clearInterval(intervalId)
      if (throttleTimer.current) clearTimeout(throttleTimer.current)
    }
  }, [sessionId, applySnapshot])

  useEffect(() => {
    return () => {
      mountedRef.current = false
    }
  }, [])

  return { state, isConnected }
}

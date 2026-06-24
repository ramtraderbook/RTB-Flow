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
 */
import { useState, useEffect, useRef, useCallback } from 'react'

const POLL_MS = 500
const THROTTLE_MS = 250  // max 4 updates/s

const BASE_URL = `http://${window.location.hostname}:8000`

export default function useNautilusSessionState(sessionId) {
  const [state, setState] = useState(null)
  const [isConnected, setIsConnected] = useState(false)

  const mountedRef = useRef(true)
  const lastUpdateRef = useRef(0)
  const pendingRef = useRef(null)
  const throttleTimer = useRef(null)

  const flushPending = useCallback(() => {
    if (pendingRef.current !== null && mountedRef.current) {
      setState(pendingRef.current)
      pendingRef.current = null
    }
    throttleTimer.current = null
    lastUpdateRef.current = Date.now()
  }, [])

  const applySnapshot = useCallback((snapshot) => {
    if (!mountedRef.current) return

    // Treat offline/absent as null so the panel shows the waiting placeholder
    const nextState = snapshot && snapshot.status !== 'offline' ? snapshot : null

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
  }, [flushPending])

  useEffect(() => {
    mountedRef.current = true

    // No sessionId → reset to offline immediately
    if (!sessionId) {
      setState(null)
      setIsConnected(false)
      return
    }

    let intervalId = null

    const fetchState = async () => {
      try {
        const resp = await fetch(
          `${BASE_URL}/api/nautilus/live/sessions/${encodeURIComponent(sessionId)}/state`,
        )
        if (!mountedRef.current) return
        if (resp.ok) {
          const data = await resp.json()
          if (!mountedRef.current) return
          setIsConnected(true)
          applySnapshot(data)
        } else {
          setIsConnected(false)
          applySnapshot(null)
        }
      } catch {
        if (mountedRef.current) {
          setIsConnected(false)
          applySnapshot(null)
        }
      }
    }

    fetchState()
    intervalId = setInterval(fetchState, POLL_MS)

    return () => {
      mountedRef.current = false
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

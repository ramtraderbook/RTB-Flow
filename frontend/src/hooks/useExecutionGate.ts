/**
 * useExecutionGate — polls GET /api/nautilus/live/gate-status for the current
 * session's ExecutionGate status (enabled/dry_run/caps/kill-switch state).
 *
 * Read-only surface: this hook never mutates gate state. Follows the same
 * polling/throttle conventions as useNautilusSessions (500ms poll, 250ms
 * throttle → ≤4 re-renders/s).
 *
 * Session-scoped: when `sessionId` is provided, the request carries
 * `?session_id=` so the panel reflects THAT session's gate — not the legacy
 * singleton. When `sessionId` is null/undefined, falls back to singleton
 * behavior (backward-compatible).
 *
 * Freshness/honesty: when the backend reports `{"status":"unavailable"}`
 * (freshness gate — session snapshot is stale/offline) or the poll itself
 * fails/errors, the hook keeps the last known-good `gateStatus` but flips
 * `isStale` to true so callers never render frozen live-looking values with
 * full confidence.
 *
 * Returns: { gateStatus, isLoading, isStale }
 *   gateStatus — latest known-good gate-status payload, or null before first success
 *   isLoading  — true until the first response (success or failure) arrives
 *   isStale    — true when the latest poll failed OR returned status:"unavailable"
 */
import { useState, useEffect, useRef, useCallback } from 'react'
import { LAB_API_BASE as BASE_URL } from '../config/endpoints'

const POLL_MS = 1000
const THROTTLE_MS = 250

export interface UseExecutionGateResult {
  gateStatus: any | null
  isLoading: boolean
  isStale: boolean
}

export default function useExecutionGate(sessionId?: string | null): UseExecutionGateResult {
  const [gateStatus, setGateStatus] = useState<any | null>(null)
  const [isLoading, setIsLoading] = useState(true)
  const [isStale, setIsStale] = useState(false)

  const mountedRef = useRef(true)
  const lastUpdateRef = useRef(0)
  const pendingRef = useRef<any | null>(null)
  const throttleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const flushPending = useCallback(() => {
    if (pendingRef.current !== null && mountedRef.current) {
      setGateStatus(pendingRef.current)
      pendingRef.current = null
    }
    throttleTimer.current = null
    lastUpdateRef.current = Date.now()
  }, [])

  const applyStatus = useCallback((data: any) => {
    if (!mountedRef.current) return
    const now = Date.now()
    const elapsed = now - lastUpdateRef.current

    if (elapsed >= THROTTLE_MS) {
      lastUpdateRef.current = now
      pendingRef.current = null
      if (throttleTimer.current) {
        clearTimeout(throttleTimer.current)
        throttleTimer.current = null
      }
      setGateStatus(data)
    } else {
      pendingRef.current = data
      if (!throttleTimer.current) {
        throttleTimer.current = setTimeout(flushPending, THROTTLE_MS - elapsed)
      }
    }
  }, [flushPending])

  useEffect(() => {
    mountedRef.current = true
    let intervalId: ReturnType<typeof setInterval> | null = null

    const url = sessionId
      ? `${BASE_URL}/api/nautilus/live/gate-status?session_id=${encodeURIComponent(sessionId)}`
      : `${BASE_URL}/api/nautilus/live/gate-status`

    const fetchStatus = async () => {
      try {
        const resp = await fetch(url)
        if (!mountedRef.current) return
        if (resp.ok) {
          const data = await resp.json()
          if (!mountedRef.current) return
          setIsLoading(false)
          if (data && data.status === 'unavailable') {
            // Freshness gate tripped — do NOT overwrite last known-good state
            // with a confident-looking payload; just flag staleness.
            setIsStale(true)
          } else {
            setIsStale(false)
            applyStatus(data)
          }
        } else {
          if (mountedRef.current) {
            setIsLoading(false)
            setIsStale(true)
          }
        }
      } catch {
        if (mountedRef.current) {
          setIsLoading(false)
          setIsStale(true)
        }
      }
    }

    fetchStatus()
    intervalId = setInterval(fetchStatus, POLL_MS)

    return () => {
      mountedRef.current = false
      if (intervalId) clearInterval(intervalId)
      if (throttleTimer.current) clearTimeout(throttleTimer.current)
    }
  }, [applyStatus, sessionId])

  return { gateStatus, isLoading, isStale }
}

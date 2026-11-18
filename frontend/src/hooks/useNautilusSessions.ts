/**
 * useNautilusSessions — polls /api/nautilus/live/sessions for all active sessions.
 *
 * Polls every 500ms. Throttles React state updates to 4fps (250ms) to keep
 * re-renders within the ≤4/s project limit.
 *
 * Returns: { sessions, isLoading }
 *   sessions   — array of lightweight session summary objects, or [] on error
 *   isLoading  — true until the first successful response arrives
 */
import { useState, useEffect, useRef, useCallback } from 'react'
import { LAB_API_BASE as BASE_URL } from '../config/endpoints'

const POLL_MS = 500
const THROTTLE_MS = 250

export interface UseNautilusSessionsResult {
  sessions: any[]
  isLoading: boolean
}

export default function useNautilusSessions(): UseNautilusSessionsResult {
  const [sessions, setSessions] = useState<any[]>([])
  const [isLoading, setIsLoading] = useState(true)

  const mountedRef = useRef(true)
  const lastUpdateRef = useRef(0)
  const pendingRef = useRef<any[] | null>(null)
  const throttleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const flushPending = useCallback(() => {
    if (pendingRef.current !== null && mountedRef.current) {
      setSessions(pendingRef.current)
      pendingRef.current = null
    }
    throttleTimer.current = null
    lastUpdateRef.current = Date.now()
  }, [])

  const applySessions = useCallback((list: any[]) => {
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
      setSessions(list)
    } else {
      pendingRef.current = list
      if (!throttleTimer.current) {
        throttleTimer.current = setTimeout(flushPending, THROTTLE_MS - elapsed)
      }
    }
  }, [flushPending])

  useEffect(() => {
    mountedRef.current = true
    let intervalId: ReturnType<typeof setInterval> | null = null

    const fetchSessions = async () => {
      try {
        const resp = await fetch(`${BASE_URL}/api/nautilus/live/sessions`)
        if (!mountedRef.current) return
        if (resp.ok) {
          const data = await resp.json()
          if (!mountedRef.current) return
          setIsLoading(false)
          applySessions(Array.isArray(data) ? data : [])
        } else {
          // HTTP error (e.g. 500) — unblock the loading state; keep stale sessions
          if (mountedRef.current) {
            setIsLoading(false)
          }
        }
      } catch {
        // Network error — keep stale data, do not reset isLoading if already loaded
        if (mountedRef.current) {
          setIsLoading(false)
        }
      }
    }

    fetchSessions()
    intervalId = setInterval(fetchSessions, POLL_MS)

    return () => {
      mountedRef.current = false
      if (intervalId) clearInterval(intervalId)
      if (throttleTimer.current) clearTimeout(throttleTimer.current)
    }
  }, [applySessions])

  useEffect(() => {
    return () => {
      mountedRef.current = false
    }
  }, [])

  return { sessions, isLoading }
}

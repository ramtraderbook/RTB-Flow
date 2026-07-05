/**
 * useAccountStatus — polls GET /api/nautilus/live/account-status for the
 * latest known account balance/equity/connection snapshot.
 *
 * Read-only surface: never mutates account/exec-client state. Same
 * polling/throttle cadence as useExecutionGate/useNautilusSessions.
 *
 * Returns: { accountStatus, isLoading }
 */
import { useState, useEffect, useRef, useCallback } from 'react'
import { API_BASE as BASE_URL } from '../config/endpoints'

const POLL_MS = 1000
const THROTTLE_MS = 250

export interface UseAccountStatusResult {
  accountStatus: any | null
  isLoading: boolean
}

export default function useAccountStatus(): UseAccountStatusResult {
  const [accountStatus, setAccountStatus] = useState<any | null>(null)
  const [isLoading, setIsLoading] = useState(true)

  const mountedRef = useRef(true)
  const lastUpdateRef = useRef(0)
  const pendingRef = useRef<any | null>(null)
  const throttleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const flushPending = useCallback(() => {
    if (pendingRef.current !== null && mountedRef.current) {
      setAccountStatus(pendingRef.current)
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
      setAccountStatus(data)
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

    const fetchStatus = async () => {
      try {
        const resp = await fetch(`${BASE_URL}/api/nautilus/live/account-status`)
        if (!mountedRef.current) return
        if (resp.ok) {
          const data = await resp.json()
          if (!mountedRef.current) return
          setIsLoading(false)
          applyStatus(data)
        } else {
          if (mountedRef.current) setIsLoading(false)
        }
      } catch {
        if (mountedRef.current) setIsLoading(false)
      }
    }

    fetchStatus()
    intervalId = setInterval(fetchStatus, POLL_MS)

    return () => {
      mountedRef.current = false
      if (intervalId) clearInterval(intervalId)
      if (throttleTimer.current) clearTimeout(throttleTimer.current)
    }
  }, [applyStatus])

  return { accountStatus, isLoading }
}

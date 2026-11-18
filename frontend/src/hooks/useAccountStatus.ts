/**
 * useAccountStatus — polls GET /api/nautilus/live/account-status for the
 * latest known account balance/equity/connection snapshot.
 *
 * Read-only surface: never mutates account/exec-client state. Same
 * polling/throttle cadence as useExecutionGate/useNautilusSessions.
 *
 * Session-scoped: when `sessionId` is provided, the request carries
 * `?session_id=` so the panel reflects THAT session's account — not the
 * legacy singleton. When `sessionId` is null/undefined, falls back to
 * singleton behavior (backward-compatible).
 *
 * Freshness/honesty: when the backend reports `{"status":"unavailable"}`
 * (freshness gate) or the poll fails/errors, the hook keeps the last
 * known-good `accountStatus` but flips `isStale` to true so callers never
 * render frozen live-looking values with full confidence.
 *
 * The full backend payload is passed through as-is — this includes `source`
 * ("venue" | "internal_ledger"), `data_stale`, `last_data_ts` and
 * `initial_capital` in addition to `balance`/`equity`/`connected`. Callers
 * (e.g. AccountStatusPanel) are responsible for rendering those honesty
 * fields; this hook does not drop or narrow any field from the response.
 *
 * Returns: { accountStatus, isLoading, isStale }
 */
import { useState, useEffect, useRef, useCallback } from 'react'
import { LAB_API_BASE as BASE_URL } from '../config/endpoints'

const POLL_MS = 1000
const THROTTLE_MS = 250

export interface AccountStatus {
  balance?: number
  equity?: number
  initial_capital?: number
  connected?: boolean
  data_stale?: boolean
  last_data_ts?: number | null
  source?: 'venue' | 'internal_ledger'
}

export interface UseAccountStatusResult {
  accountStatus: AccountStatus | null
  isLoading: boolean
  isStale: boolean
}

export default function useAccountStatus(sessionId?: string | null): UseAccountStatusResult {
  const [accountStatus, setAccountStatus] = useState<any | null>(null)
  const [isLoading, setIsLoading] = useState(true)
  const [isStale, setIsStale] = useState(false)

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

    const url = sessionId
      ? `${BASE_URL}/api/nautilus/live/account-status?session_id=${encodeURIComponent(sessionId)}`
      : `${BASE_URL}/api/nautilus/live/account-status`

    const fetchStatus = async () => {
      try {
        const resp = await fetch(url)
        if (!mountedRef.current) return
        if (resp.ok) {
          const data = await resp.json()
          if (!mountedRef.current) return
          setIsLoading(false)
          if (data && data.status === 'unavailable') {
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

  return { accountStatus, isLoading, isStale }
}

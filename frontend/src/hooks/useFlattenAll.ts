/**
 * useFlattenAll — exposes a flattenAll() action calling
 * POST /api/nautilus/live/flatten (kill-switch / panic close-everything).
 *
 * Single-click, no client-side confirmation gate (per ui-operator-contract:
 * "MUST NOT require any confirmation step beyond a single click"). The hook
 * only tracks in-flight/last-result state so the caller can render an
 * acknowledgement.
 *
 * Session-scoped: when `sessionId` is provided, the request carries
 * `?session_id=` so the flatten targets THAT session — not the legacy
 * singleton. When `sessionId` is null/undefined, falls back to singleton
 * behavior (backward-compatible).
 *
 * NOTE: `lastResult` is the raw parsed JSON body of a 2xx response — it can
 * still carry a body like `{"status":"not_running"}` that is NOT an actual
 * flatten acceptance. Deciding whether that counts as a real success is the
 * caller's responsibility (see FlattenAllButton), because "2xx" and
 * "flatten actually happened" are not the same thing.
 *
 * Returns: { flattenAll, isPending, lastResult, lastError }
 *   flattenAll  — async () => void, POSTs immediately
 *   isPending   — true while the request is in flight
 *   lastResult  — parsed JSON body of the last successful (2xx) response, or null
 *   lastError   — error message string of the last failed response, or null
 */
import { useState, useCallback } from 'react'
import { API_BASE as BASE_URL } from '../config/endpoints'

export interface UseFlattenAllResult {
  flattenAll: () => Promise<void>
  isPending: boolean
  lastResult: any | null
  lastError: string | null
}

export default function useFlattenAll(sessionId?: string | null): UseFlattenAllResult {
  const [isPending, setIsPending] = useState(false)
  const [lastResult, setLastResult] = useState<any | null>(null)
  const [lastError, setLastError] = useState<string | null>(null)

  const flattenAll = useCallback(async () => {
    setIsPending(true)
    setLastError(null)
    try {
      const url = sessionId
        ? `${BASE_URL}/api/nautilus/live/flatten?session_id=${encodeURIComponent(sessionId)}`
        : `${BASE_URL}/api/nautilus/live/flatten`
      const resp = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
      })
      if (resp.ok) {
        const data = await resp.json().catch(() => ({}))
        setLastResult(data)
      } else {
        const data = await resp.json().catch(() => ({}))
        setLastError(data.detail ?? `Error ${resp.status}`)
      }
    } catch {
      setLastError('Connection error')
    } finally {
      setIsPending(false)
    }
  }, [sessionId])

  return { flattenAll, isPending, lastResult, lastError }
}

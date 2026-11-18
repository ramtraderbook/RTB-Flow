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
 * Auth: when `token` is a non-empty string, the request carries header
 * `X-RTB-Live-Token: <token>` (opt-in RTB_LIVE_API_TOKEN gate). Empty/absent
 * token → no auth header at all (backward-compat). A 401 response is surfaced
 * distinctly via `isUnauthorized` + a clear `lastError` message rather than a
 * silent/generic failure — this is the panic button, it must never fail
 * quietly.
 *
 * Returns: { flattenAll, isPending, lastResult, lastError, isUnauthorized }
 *   flattenAll     — async () => void, POSTs immediately
 *   isPending      — true while the request is in flight
 *   lastResult     — parsed JSON body of the last successful (2xx) response, or null
 *   lastError      — error message string of the last failed response, or null
 *   isUnauthorized — true when the last request was rejected with 401
 */
import { useState, useCallback } from 'react'
import { LAB_API_BASE as BASE_URL } from '../config/endpoints'
import { buildLiveAuthHeaders, UNAUTHORIZED_MESSAGE } from './useLiveApiToken'

export interface UseFlattenAllResult {
  flattenAll: () => Promise<void>
  isPending: boolean
  lastResult: any | null
  lastError: string | null
  isUnauthorized: boolean
}

export default function useFlattenAll(sessionId?: string | null, token?: string | null): UseFlattenAllResult {
  const [isPending, setIsPending] = useState(false)
  const [lastResult, setLastResult] = useState<any | null>(null)
  const [lastError, setLastError] = useState<string | null>(null)
  const [isUnauthorized, setIsUnauthorized] = useState(false)

  const flattenAll = useCallback(async () => {
    setIsPending(true)
    setLastError(null)
    setIsUnauthorized(false)
    try {
      const url = sessionId
        ? `${BASE_URL}/api/nautilus/live/flatten?session_id=${encodeURIComponent(sessionId)}`
        : `${BASE_URL}/api/nautilus/live/flatten`
      const resp = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...buildLiveAuthHeaders(token) },
      })
      if (resp.ok) {
        const data = await resp.json().catch(() => ({}))
        setLastResult(data)
      } else if (resp.status === 401) {
        setIsUnauthorized(true)
        setLastError(UNAUTHORIZED_MESSAGE)
      } else {
        const data = await resp.json().catch(() => ({}))
        setLastError(data.detail ?? `Error ${resp.status}`)
      }
    } catch {
      setLastError('Connection error')
    } finally {
      setIsPending(false)
    }
  }, [sessionId, token])

  return { flattenAll, isPending, lastResult, lastError, isUnauthorized }
}

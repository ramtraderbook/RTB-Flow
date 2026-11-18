/**
 * useClearDiagnostic — exposes a clearDiagnostic() action calling
 * POST /api/nautilus/live/clear-diagnostic (clears a `reconciliation_refused`
 * diagnostic snapshot so a fresh Start becomes usable again).
 *
 * Mirrors useFlattenAll's shape/token handling (see that hook's docstring for
 * the full auth contract).
 *
 * Session-scoped: when `sessionId` is provided, the request carries
 * `?session_id=` so it targets THAT session's diagnostic — otherwise falls
 * back to the legacy singleton.
 *
 * Backend response contract:
 *   {"status":"cleared"} — a reconciliation_refused diagnostic was present and removed.
 *   {"status":"noop"}    — no diagnostic snapshot was present (nothing to clear).
 *   HTTP 409              — the snapshot present is NOT a diagnostic (refused to touch it).
 *   HTTP 401               — the live API token is required and missing/wrong.
 *
 * Auth: when `token` is a non-empty string, the request carries header
 * `X-RTB-Live-Token: <token>` (opt-in RTB_LIVE_API_TOKEN gate). Empty/absent
 * token → no auth header at all (backward-compat). A 401 response is
 * surfaced distinctly via `isUnauthorized` + a clear `lastError` message
 * rather than a silent/generic failure.
 *
 * Returns: { clearDiagnostic, isPending, lastResult, lastError, isUnauthorized }
 *   clearDiagnostic — async () => void, POSTs immediately
 *   isPending       — true while the request is in flight
 *   lastResult      — parsed JSON body of the last successful (2xx) response, or null
 *   lastError       — error message string of the last failed response, or null
 *   isUnauthorized  — true when the last request was rejected with 401
 */
import { useState, useCallback } from 'react'
import { LAB_API_BASE as BASE_URL } from '../config/endpoints'
import { buildLiveAuthHeaders, UNAUTHORIZED_MESSAGE } from './useLiveApiToken'

export interface UseClearDiagnosticResult {
  clearDiagnostic: () => Promise<void>
  isPending: boolean
  lastResult: any | null
  lastError: string | null
  isUnauthorized: boolean
}

export default function useClearDiagnostic(sessionId?: string | null, token?: string | null): UseClearDiagnosticResult {
  const [isPending, setIsPending] = useState(false)
  const [lastResult, setLastResult] = useState<any | null>(null)
  const [lastError, setLastError] = useState<string | null>(null)
  const [isUnauthorized, setIsUnauthorized] = useState(false)

  const clearDiagnostic = useCallback(async () => {
    setIsPending(true)
    setLastError(null)
    setIsUnauthorized(false)
    try {
      const url = sessionId
        ? `${BASE_URL}/api/nautilus/live/clear-diagnostic?session_id=${encodeURIComponent(sessionId)}`
        : `${BASE_URL}/api/nautilus/live/clear-diagnostic`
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
        // FastAPI 4xx returns {detail: string}; a 422 returns detail as an
        // array of objects (React would refuse to render it) — guard the type.
        setLastError(typeof data.detail === 'string' ? data.detail : `Error ${resp.status}`)
      }
    } catch {
      setLastError('Connection error')
    } finally {
      setIsPending(false)
    }
  }, [sessionId, token])

  return { clearDiagnostic, isPending, lastResult, lastError, isUnauthorized }
}

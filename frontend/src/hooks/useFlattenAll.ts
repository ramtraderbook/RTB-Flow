/**
 * useFlattenAll — exposes a flattenAll() action calling
 * POST /api/nautilus/live/flatten (kill-switch / panic close-everything).
 *
 * Single-click, no client-side confirmation gate (per ui-operator-contract:
 * "MUST NOT require any confirmation step beyond a single click"). The hook
 * only tracks in-flight/last-result state so the caller can render an
 * acknowledgement.
 *
 * Returns: { flattenAll, isPending, lastResult, lastError }
 *   flattenAll  — async () => void, POSTs immediately
 *   isPending   — true while the request is in flight
 *   lastResult  — parsed JSON body of the last successful response, or null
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

export default function useFlattenAll(): UseFlattenAllResult {
  const [isPending, setIsPending] = useState(false)
  const [lastResult, setLastResult] = useState<any | null>(null)
  const [lastError, setLastError] = useState<string | null>(null)

  const flattenAll = useCallback(async () => {
    setIsPending(true)
    setLastError(null)
    try {
      const resp = await fetch(`${BASE_URL}/api/nautilus/live/flatten`, {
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
      setLastError('Error de conexión')
    } finally {
      setIsPending(false)
    }
  }, [])

  return { flattenAll, isPending, lastResult, lastError }
}

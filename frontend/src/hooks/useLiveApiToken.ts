/**
 * useLiveApiToken — persists an optional operator-supplied live API token to
 * localStorage (key `rtb_live_api_token`).
 *
 * When the backend is deployed with `RTB_LIVE_API_TOKEN` set, mutating live
 * endpoints (/start /stop /flatten) require the caller to send that token via
 * header `X-RTB-Live-Token` (or `Authorization: Bearer`). This hook lets the
 * operator paste the token once per browser; it is NEVER hard-coded and NEVER
 * logged — it only lives in this browser's localStorage + component state.
 *
 * When the field is empty, `buildLiveAuthHeaders` returns `{}` so callers send
 * no auth header at all (backward-compat with an unset RTB_LIVE_API_TOKEN).
 *
 * Returns: { token, setToken }
 */
import { useState, useCallback } from 'react'

const STORAGE_KEY = 'rtb_live_api_token'

function readStoredToken(): string {
  if (typeof window === 'undefined') return ''
  try {
    return window.localStorage.getItem(STORAGE_KEY) ?? ''
  } catch {
    // localStorage unavailable (private mode, disabled storage, SSR) —
    // fall back to in-memory-only for this session.
    return ''
  }
}

export interface UseLiveApiTokenResult {
  token: string
  setToken: (next: string) => void
}

export default function useLiveApiToken(): UseLiveApiTokenResult {
  const [token, setTokenState] = useState<string>(readStoredToken)

  const setToken = useCallback((next: string) => {
    setTokenState(next)
    try {
      if (typeof window !== 'undefined') {
        if (next) window.localStorage.setItem(STORAGE_KEY, next)
        else window.localStorage.removeItem(STORAGE_KEY)
      }
    } catch {
      // Ignore storage failures — token still works for this session via state.
    }
  }, [])

  return { token, setToken }
}

/**
 * buildLiveAuthHeaders — returns `{ 'X-RTB-Live-Token': token }` when `token`
 * is a non-empty string, or `{}` otherwise (no header sent at all).
 */
export function buildLiveAuthHeaders(token?: string | null): Record<string, string> {
  if (!token) return {}
  return { 'X-RTB-Live-Token': token }
}

export const UNAUTHORIZED_MESSAGE = 'Unauthorized — set the live API token'

/**
 * useNautilusLive — WebSocket hook for the Nautilus live engine panel.
 *
 * Opens a WS connection to /ws/nautilus/live. Auto-reconnects with exponential
 * backoff (max 30s). Throttles state updates to 4fps to avoid unnecessary
 * React re-renders.
 *
 * Returns: { state, isConnected }
 *   state — latest snapshot object from the engine, or null if offline/connecting
 *   isConnected — true while the WS connection is open
 */
import { useState, useEffect, useRef, useCallback } from 'react'
import { WS_BASE } from '../config/endpoints'

const WS_URL = `${WS_BASE}/ws/nautilus/live`
const THROTTLE_MS = 250   // max 4 updates/s
const BACKOFF_BASE_MS = 1_000
const BACKOFF_MAX_MS = 30_000
const BACKOFF_MULTIPLIER = 2

export interface UseNautilusLiveResult {
  state: any | null
  isConnected: boolean
}

export default function useNautilusLive(): UseNautilusLiveResult {
  const [state, setState] = useState<any | null>(null)
  const [isConnected, setIsConnected] = useState(false)

  const wsRef = useRef<WebSocket | null>(null)
  const reconnectTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const backoffRef = useRef(BACKOFF_BASE_MS)
  const lastUpdateRef = useRef(0)
  const pendingRef = useRef<any | null>(null)
  const throttleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mountedRef = useRef(true)

  const flushPending = useCallback(() => {
    if (pendingRef.current !== null && mountedRef.current) {
      setState(pendingRef.current)
      pendingRef.current = null
    }
    throttleTimer.current = null
    lastUpdateRef.current = Date.now()
  }, [])

  const handleMessage = useCallback((data: any) => {
    if (!mountedRef.current) return

    if (data.type === 'offline') {
      pendingRef.current = null
      setState(null)
      return
    }

    if (data.type === 'snapshot' && data.data) {
      const now = Date.now()
      const elapsed = now - lastUpdateRef.current

      if (elapsed >= THROTTLE_MS) {
        // Deliver immediately
        lastUpdateRef.current = now
        pendingRef.current = null
        if (throttleTimer.current) {
          clearTimeout(throttleTimer.current)
          throttleTimer.current = null
        }
        setState(data.data)
      } else {
        // Buffer — deliver after remaining throttle window
        pendingRef.current = data.data
        if (!throttleTimer.current) {
          throttleTimer.current = setTimeout(flushPending, THROTTLE_MS - elapsed)
        }
      }
    }
  }, [flushPending])

  const connect = useCallback(() => {
    if (!mountedRef.current) return

    const ws = new WebSocket(WS_URL)
    wsRef.current = ws

    ws.onopen = () => {
      if (!mountedRef.current) { ws.close(); return }
      setIsConnected(true)
      backoffRef.current = BACKOFF_BASE_MS  // reset backoff on success
    }

    ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data)
        handleMessage(data)
      } catch {
        // ignore malformed frames
      }
    }

    ws.onclose = () => {
      if (!mountedRef.current) return
      setIsConnected(false)
      setState(null)
      scheduleReconnect()
    }

    ws.onerror = () => {
      // onclose will fire after onerror — let it handle reconnect
    }
  }, [handleMessage]) // eslint-disable-line react-hooks/exhaustive-deps

  const scheduleReconnect = useCallback(() => {
    if (!mountedRef.current) return
    const delay = backoffRef.current
    backoffRef.current = Math.min(delay * BACKOFF_MULTIPLIER, BACKOFF_MAX_MS)
    reconnectTimer.current = setTimeout(connect, delay)
  }, [connect])

  useEffect(() => {
    mountedRef.current = true
    connect()

    return () => {
      mountedRef.current = false
      if (reconnectTimer.current) clearTimeout(reconnectTimer.current)
      if (throttleTimer.current) clearTimeout(throttleTimer.current)
      if (wsRef.current) {
        wsRef.current.onclose = null  // prevent reconnect on unmount close
        wsRef.current.close()
      }
    }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  return { state, isConnected }
}

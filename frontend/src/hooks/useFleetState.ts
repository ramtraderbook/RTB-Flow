/**
 * useFleetState — polls GET /api/nautilus/fleet/state for the multi-bot fleet
 * dashboard (Paso 11 MVP, design D2/D5).
 *
 * Polls every POLL_MS (default 2500ms — a fleet-control operator dashboard,
 * not a tick-by-tick monitor; the supervisor itself only republishes once per
 * 5s tick, see docs/MULTIBOT_FLEET_DASHBOARD_DESIGN.md D2). React state
 * updates are additionally throttled to THROTTLE_MS (250ms → ≤4 renders/s,
 * matching the project-wide visual throttle rule), mirroring
 * useNautilusSessions's pattern.
 *
 * Exposes start/stop/restart actions that POST to
 * /api/nautilus/fleet/nodes/{session_id}/{action}. These mutate server state
 * (file-bus request files, design D3) — the hook does NOT optimistically
 * update local state; it lets the next poll tick reflect the new state, and
 * instead surfaces the HTTP outcome (including 404/409/503/202) to the caller
 * so the UI can show a clear, per-action message.
 *
 * Returns: { nodes, status, isLoading, error, startNode, stopNode, restartNode, actionState }
 *   nodes        — array of declared fleet nodes (empty when offline)
 *   status       — 'offline' | 'online' (raw fleet state status field)
 *   isLoading    — true until the first response (success or failure) arrives
 *   error        — last poll error message, or null
 *   startNode/stopNode/restartNode — (session_id: string) => Promise<FleetActionResult>
 *   actionState  — map of session_id -> { pending, lastResult } for per-row UI feedback
 */
import { useState, useEffect, useRef, useCallback } from 'react'
import { LAB_API_BASE as BASE_URL } from '../config/endpoints'

const POLL_MS = 2500
const THROTTLE_MS = 250

export interface FleetNode {
  name?: string
  strategy?: string
  session_id: string
  state: string
  restarts_in_window?: number
  backoff_index?: number
  restart_due_at?: number | null
  last_exit_code?: number | null
  /** Per-node heartbeat (seconds since epoch), from NodeSupervisor.to_fleet_dict().
   * null/absent when no snapshot has been written yet (e.g. STARTING). NOT the
   * same field as the supervisor-level heartbeat_ts at the payload top level. */
  heartbeat_ts?: number | null
  /** S6 safety fields (missing data is null/absent, never coerced to false). */
  possible_open_position?: boolean | null
  died_with_position?: boolean | null
  unconfirmed_flat?: boolean | null
  flatten_command?: string | null
  protection_fault_count?: number | null
  safety_net_count?: number | null
  data_delay_entry_hold?: boolean | null
  unproved_in_a_row?: number | null
  kill_switch_tripped?: boolean | null
  flatten_failure?: boolean | null
  daily_loss_used_usdt?: number | null
  daily_loss_limit_usdt?: number | null
  [key: string]: unknown
}

export interface FleetActionResult {
  ok: boolean
  httpStatus: number
  status?: string
  detail?: string
}

interface ActionEntry {
  pending: boolean
  lastResult: FleetActionResult | null
}

export interface UseFleetStateResult {
  nodes: FleetNode[]
  status: string
  isLoading: boolean
  error: string | null
  startNode: (sessionId: string) => Promise<FleetActionResult>
  stopNode: (sessionId: string) => Promise<FleetActionResult>
  restartNode: (sessionId: string) => Promise<FleetActionResult>
  actionState: Record<string, ActionEntry>
  observedAt: number | null
  refresh: () => void
}

async function postAction(sessionId: string, action: 'start' | 'stop' | 'restart'): Promise<FleetActionResult> {
  try {
    const resp = await fetch(
      `${BASE_URL}/api/nautilus/fleet/nodes/${encodeURIComponent(sessionId)}/${action}`,
      { method: 'POST' },
    )
    let body: any = null
    try {
      body = await resp.json()
    } catch {
      body = null
    }
    return {
      ok: resp.ok,
      httpStatus: resp.status,
      status: body?.status,
      detail: body?.detail ?? body?.status,
    }
  } catch (exc: any) {
    return { ok: false, httpStatus: 0, detail: exc?.message ?? 'network error' }
  }
}

export default function useFleetState(pollMs: number = POLL_MS): UseFleetStateResult {
  const [nodes, setNodes] = useState<FleetNode[]>([])
  const [status, setStatus] = useState<string>('offline')
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [actionState, setActionState] = useState<Record<string, ActionEntry>>({})
  const [observedAt, setObservedAt] = useState<number | null>(null)

  const mountedRef = useRef(true)
  const lastUpdateRef = useRef(0)
  const pendingRef = useRef<{ nodes: FleetNode[]; status: string } | null>(null)
  const throttleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const flushPending = useCallback(() => {
    if (pendingRef.current !== null && mountedRef.current) {
      setNodes(pendingRef.current.nodes)
      setStatus(pendingRef.current.status)
      pendingRef.current = null
    }
    throttleTimer.current = null
    lastUpdateRef.current = Date.now()
  }, [])

  const applyState = useCallback((next: { nodes: FleetNode[]; status: string }) => {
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
      setNodes(next.nodes)
      setStatus(next.status)
    } else {
      pendingRef.current = next
      if (!throttleTimer.current) {
        throttleTimer.current = setTimeout(flushPending, THROTTLE_MS - elapsed)
      }
    }
  }, [flushPending])

  const fetchState = useCallback(async () => {
    try {
      const resp = await fetch(`${BASE_URL}/api/nautilus/fleet/state`)
      if (!mountedRef.current) return
      if (resp.ok) {
        const data = await resp.json()
        if (!mountedRef.current) return
        setObservedAt(Date.now() / 1000)
        setIsLoading(false)
        setError(null)
        const nextStatus = data?.status === 'offline' ? 'offline' : 'online'
        applyState({ nodes: Array.isArray(data?.nodes) ? data.nodes : [], status: nextStatus })
      } else {
        if (mountedRef.current) {
          setIsLoading(false)
          setError(`HTTP ${resp.status}`)
        }
      }
    } catch (exc: any) {
      if (mountedRef.current) {
        setIsLoading(false)
        setError(exc?.message ?? 'network error')
      }
    }
  }, [applyState])

  useEffect(() => {
    mountedRef.current = true
    let intervalId: ReturnType<typeof setInterval> | null = null

    void Promise.resolve().then(fetchState)
    intervalId = setInterval(fetchState, pollMs)

    return () => {
      mountedRef.current = false
      if (intervalId) clearInterval(intervalId)
      if (throttleTimer.current) clearTimeout(throttleTimer.current)
    }
  }, [fetchState, pollMs])

  const runAction = useCallback(
    async (sessionId: string, action: 'start' | 'stop' | 'restart'): Promise<FleetActionResult> => {
      setActionState((prev) => ({
        ...prev,
        [sessionId]: { pending: true, lastResult: prev[sessionId]?.lastResult ?? null },
      }))
      const result = await postAction(sessionId, action)
      if (mountedRef.current) {
        setActionState((prev) => ({ ...prev, [sessionId]: { pending: false, lastResult: result } }))
        // Kick an immediate refresh so the UI doesn't wait a full poll interval
        // to reflect the action's effect (best-effort — the file-bus request
        // still needs at least one supervisor tick to be consumed).
        fetchState()
      }
      return result
    },
    [fetchState],
  )

  const startNode = useCallback((sessionId: string) => runAction(sessionId, 'start'), [runAction])
  const stopNode = useCallback((sessionId: string) => runAction(sessionId, 'stop'), [runAction])
  const restartNode = useCallback((sessionId: string) => runAction(sessionId, 'restart'), [runAction])

  return { nodes, status, isLoading, error, startNode, stopNode, restartNode, actionState, observedAt, refresh: fetchState }
}

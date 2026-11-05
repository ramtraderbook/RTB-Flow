/**
 * useRobustnessJob — shared launch + poll state machine for the three
 * Robustness feeds (Familia A / WFO / Scenarios). Each tab instantiates it
 * with its own endpoint prefix + localStorage key; the machine is otherwise
 * identical, so the three hand-cloned copies that used to live in
 * RobustnessPanel.tsx collapse into this one hook.
 *
 * Behavior preserved verbatim from the original per-tab machine (covered by
 * RobustnessPanel.test.jsx):
 *   - setInterval(POLL_INTERVAL_MS) while status==='running', cleared on any
 *     terminal state (done/error/cancelled/404) or unmount.
 *   - 404 → "expired" (backend restarted, job lost); 5xx/other non-ok →
 *     unlock the form + re-runnable error; network reject → same.
 *   - 422 from /run → inline form error; other non-ok → error banner.
 *
 * New capabilities (this reform):
 *   - Reattach after F5: the active job_id + its start time are persisted to
 *     localStorage; on mount the hook re-queries /status and reattaches a
 *     running job, loads a finished one, or clears+notifies on a 404 (the
 *     in-memory backend job was lost to a restart).
 *   - Cancel: POST /cancel/{job_id}, reflect the terminal `cancelled` state.
 *   - History: GET /jobs (in-memory, most-recent-first) + load a done job's
 *     /result on demand.
 *   - Live elapsed clock for a running job (from the persisted start time, so
 *     it survives reload).
 *
 * FIX (this reform): fetchResult now normalizes the FastAPI `detail` array
 * (via normalizeErrorDetail) instead of rendering `[object Object]`.
 * In-flight poll guard + a settled latch kill the "resurrection race" where a
 * stale poll resolving `running` reverts an already-terminal state.
 *
 * FIX (cross-job race, judgment-day): `settled` is a SINGLE ref reused across
 * every job this hook instance ever launches — `launch()` resets it to
 * `false` for the NEW job, so a stale in-flight request from the OLD job
 * (e.g. a poll or the on-mount reattach) that resolves AFTER a new job has
 * been launched passes the settled guard and can clobber the new job's state
 * (overwrite `job`, call `stopPolling()`, wipe `localStorage`). `activeJobIdRef`
 * additionally scopes every async response to the job_id it was requested
 * for: any response whose `jobId` no longer matches `activeJobIdRef.current`
 * is dropped before touching any state, regardless of `settled`.
 */
import { useCallback, useEffect, useRef, useState } from 'react'

export const POLL_INTERVAL_MS = 2000
const ELAPSED_TICK_MS = 1000

/**
 * Normalizes a FastAPI error `detail` field into a renderable string.
 * FastAPI's 422 validation errors return `detail` as an ARRAY of
 * `{loc, msg, type}` objects — rendering that array directly as a React
 * child crashes with "Objects are not valid as a React child". Other error
 * paths (e.g. HTTPException) return `detail` as a plain string.
 */
export function normalizeErrorDetail(detail: unknown, status: number): string {
  if (Array.isArray(detail)) {
    const joined = detail
      .map((e: any) => (e && typeof e === 'object' ? e.msg : String(e)))
      .filter(Boolean)
      .join('; ')
    return joined || `HTTP ${status}`
  }
  if (typeof detail === 'string' && detail) {
    return detail
  }
  return `HTTP ${status}`
}

interface StoredJob {
  jobId: string
  startedAt: number
}

function readStored(key: string): StoredJob | null {
  try {
    const raw = localStorage.getItem(key)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (parsed && typeof parsed.jobId === 'string') {
      return { jobId: parsed.jobId, startedAt: Number(parsed.startedAt) || Date.now() }
    }
  } catch {
    /* corrupt entry — ignore */
  }
  return null
}

function writeStored(key: string, value: StoredJob | null): void {
  try {
    if (value === null) localStorage.removeItem(key)
    else localStorage.setItem(key, JSON.stringify(value))
  } catch {
    /* storage unavailable (private mode) — non-fatal */
  }
}

export interface UseRobustnessJobConfig {
  /** Endpoint prefix, e.g. '/api/robustness' or '/api/robustness/wfo'. */
  basePath: string
  /** localStorage key for the active job_id (one per feed). */
  storageKey: string
  /** Human label used in generic job-failure messages. */
  jobLabel: string
}

export interface UseRobustnessJob {
  job: any
  result: any
  error: string | null
  expired: boolean
  reattachNotice: string | null
  busy: boolean
  cancelling: boolean
  formError: string | null
  setFormError: (msg: string | null) => void
  isRunning: boolean
  startedAt: number | null
  nowTick: number
  jobs: any[]
  jobsLoaded: boolean
  jobsError?: string | null
  launch: (body: Record<string, unknown>) => Promise<void>
  cancel: () => Promise<void>
  refreshJobs: () => Promise<void>
  loadHistoricalResult: (jobId: string) => Promise<void>
}

export function useRobustnessJob(config: UseRobustnessJobConfig): UseRobustnessJob {
  const { basePath, storageKey, jobLabel } = config

  const [job, setJob] = useState<any>(null)
  const [result, setResult] = useState<any>(null)
  const [error, setError] = useState<string | null>(null)
  const [expired, setExpired] = useState(false)
  const [reattachNotice, setReattachNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [startedAt, setStartedAt] = useState<number | null>(null)
  const [nowTick, setNowTick] = useState<number>(Date.now())
  const [jobs, setJobs] = useState<any[]>([])
  const [jobsLoaded, setJobsLoaded] = useState(false)
  const [jobsError, setJobsError] = useState<string | null>(null)

  const pollTimer = useRef<any>(null)
  const elapsedTimer = useRef<any>(null)
  const pollInFlight = useRef(false)
  // Latched true once the job reaches a terminal state. A late in-flight poll
  // that resolves `running` afterward must NOT resurrect the running UI.
  const settled = useRef(false)
  // job_id of the job this hook instance currently considers "active" (the
  // one polling/reattach/launch are acting on). Any async response scoped to
  // a DIFFERENT job_id is stale-by-definition and must be dropped — see the
  // "cross-job race" note in the module docstring above.
  const activeJobIdRef = useRef<string | null>(null)
  // Monotonic token for `loadHistoricalResult` calls, scoped SEPARATELY from
  // `activeJobIdRef` (which `launch()` resets to `null` on every call — reusing
  // it here would make a historical load race aggressively against the next
  // launch). Bumped by every `loadHistoricalResult` call AND by `launch()`, so
  // whichever fired last "wins": two fast historical loads → the later one's
  // resolution lands; a historical load followed by a launch → the launch
  // invalidates the in-flight historical fetch so it can never clobber the
  // new job's `result`.
  const historicalLoadTokenRef = useRef(0)

  const stopPolling = useCallback(() => {
    if (pollTimer.current) {
      clearInterval(pollTimer.current)
      pollTimer.current = null
    }
  }, [])

  const fetchResult = useCallback(
    async (jobId: string, opts: { guardActive?: boolean } = {}) => {
      const { guardActive = false } = opts
      const stale = () => guardActive && jobId !== activeJobIdRef.current
      try {
        const r = await fetch(`${basePath}/result/${jobId}`)
        if (stale()) return
        if (!r.ok) {
          const detail = await r.json().catch(() => ({}))
          throw new Error(normalizeErrorDetail(detail.detail, r.status))
        }
        const j = await r.json()
        if (stale()) return
        setResult(j)
      } catch (e: any) {
        if (stale()) return
        setError(`Resultado: ${e.message}`)
      }
    },
    [basePath],
  )

  const refreshJobs = useCallback(async () => {
    try {
      const r = await fetch(`${basePath}/jobs`)
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      const j = await r.json()
      if (Array.isArray(j)) {
        setJobs(j)
        setJobsLoaded(true)
        setJobsError(null)
      }
    } catch (e: any) {
      // History remains best-effort; retain prior rows without claiming freshness.
      setJobsError(e?.message || 'Error de red')
    }
  }, [basePath])

  const pollStatus = useCallback(
    async (jobId: string) => {
      if (pollInFlight.current) return
      pollInFlight.current = true
      try {
        const r = await fetch(`${basePath}/status/${jobId}`)
        // Cross-job guard FIRST (see module docstring): a stale response for
        // a job that is no longer the active one must never touch state,
        // even if `settled` was reset (false) by a newer job's launch().
        if (jobId !== activeJobIdRef.current) return
        if (settled.current) return
        if (r.status === 404) {
          settled.current = true
          stopPolling()
          setExpired(true)
          writeStored(storageKey, null)
          setJob((prev: any) => (prev ? { ...prev, status: 'not_found' } : prev))
          return
        }
        if (!r.ok) {
          settled.current = true
          stopPolling()
          setJob((prev: any) => (prev ? { ...prev, status: 'error' } : prev))
          setError(`Estado: HTTP ${r.status} — falló el sondeo; el backend puede no estar disponible. Hay que volver a ejecutar.`)
          return
        }
        const j = await r.json()
        if (jobId !== activeJobIdRef.current) return
        if (settled.current) return
        setJob(j)
        if (j.status === 'done') {
          settled.current = true
          stopPolling()
          await fetchResult(jobId, { guardActive: true })
          refreshJobs()
        } else if (j.status === 'error') {
          settled.current = true
          stopPolling()
          setError(j.error || `Falló el job de ${jobLabel}`)
          refreshJobs()
        } else if (j.status === 'cancelled') {
          settled.current = true
          stopPolling()
          writeStored(storageKey, null)
          refreshJobs()
        }
      } catch (e: any) {
        if (jobId !== activeJobIdRef.current) return
        if (settled.current) return
        settled.current = true
        stopPolling()
        setJob((prev: any) => (prev ? { ...prev, status: 'error' } : prev))
        setError(`Estado: ${e.message} — el backend pudo haberse reiniciado. Hay que volver a ejecutar.`)
      } finally {
        pollInFlight.current = false
      }
    },
    [basePath, storageKey, jobLabel, stopPolling, fetchResult, refreshJobs],
  )

  // Poll while running.
  useEffect(() => {
    if (!job?.job_id || job.status !== 'running') return
    stopPolling()
    pollTimer.current = setInterval(() => pollStatus(job.job_id), POLL_INTERVAL_MS)
    return () => stopPolling()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.job_id, job?.status])

  // Live elapsed clock while running.
  useEffect(() => {
    if (job?.status !== 'running' || startedAt == null) {
      if (elapsedTimer.current) {
        clearInterval(elapsedTimer.current)
        elapsedTimer.current = null
      }
      return
    }
    setNowTick(Date.now())
    elapsedTimer.current = setInterval(() => setNowTick(Date.now()), ELAPSED_TICK_MS)
    return () => {
      if (elapsedTimer.current) {
        clearInterval(elapsedTimer.current)
        elapsedTimer.current = null
      }
    }
  }, [job?.status, startedAt])

  // Reattach on mount + load history.
  useEffect(() => {
    refreshJobs()
    const stored = readStored(storageKey)
    if (!stored) return
    // Mark this stored job as the active one BEFORE the async gap below, so
    // a launch() that happens to race the reattach fetch (user clicks Run
    // before it resolves) correctly invalidates this response too.
    activeJobIdRef.current = stored.jobId
    let aborted = false
    ;(async () => {
      try {
        const r = await fetch(`${basePath}/status/${stored.jobId}`)
        if (aborted || stored.jobId !== activeJobIdRef.current) return
        if (r.status === 404) {
          writeStored(storageKey, null)
          setReattachNotice(
            `Se perdió un job anterior (${stored.jobId}) — el backend se reinició (los jobs viven solo en memoria). Hay que volver a ejecutar.`,
          )
          return
        }
        if (!r.ok) return
        const j = await r.json()
        if (aborted || stored.jobId !== activeJobIdRef.current) return
        setStartedAt(stored.startedAt)
        setJob(j)
        setReattachNotice(`Reconectado al job ${stored.jobId} (${j.status}).`)
        if (j.status === 'done') {
          settled.current = true
          await fetchResult(stored.jobId, { guardActive: true })
        } else if (j.status === 'error') {
          settled.current = true
          setError(j.error || `Falló el job de ${jobLabel}`)
        } else if (j.status === 'cancelled') {
          settled.current = true
          writeStored(storageKey, null)
        }
        // 'running' → the poll effect above starts on the setJob update.
      } catch {
        /* backend unreachable at mount — keep the stored id for a later retry */
      }
    })()
    return () => {
      aborted = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Cleanup on unmount.
  useEffect(() => {
    return () => {
      stopPolling()
      if (elapsedTimer.current) clearInterval(elapsedTimer.current)
    }
  }, [stopPolling])

  const launch = useCallback(
    async (body: Record<string, unknown>) => {
      setError(null)
      setExpired(false)
      setReattachNotice(null)
      setResult(null)
      settled.current = false
      // Invalidate any in-flight poll/reattach response from a PREVIOUS job
      // immediately (before the /run await below): none of them share this
      // job_id, so they'll fail the `jobId !== activeJobIdRef.current` guard
      // the moment they resolve, however late that is. Re-pointed to the
      // real job_id once /run responds.
      activeJobIdRef.current = null
      // Also invalidate any in-flight `loadHistoricalResult` call: a launch
      // must always win over a late-resolving historical fetch, regardless
      // of which one started first (see historicalLoadTokenRef docstring).
      historicalLoadTokenRef.current += 1
      setBusy(true)
      const launchedAt = Date.now()
      try {
        const r = await fetch(`${basePath}/run`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        })
        if (!r.ok) {
          const detail = await r.json().catch(() => ({}))
          const msg = normalizeErrorDetail(detail.detail, r.status)
          if (r.status === 422) setFormError(msg)
          else setError(msg)
          return
        }
        const j = await r.json()
        if (j.job_id) activeJobIdRef.current = j.job_id
        setStartedAt(launchedAt)
        setJob(j)
        if (j.job_id) writeStored(storageKey, { jobId: j.job_id, startedAt: launchedAt })
        refreshJobs()
      } catch (e: any) {
        setError(`Lanzamiento: ${e.message}`)
      } finally {
        setBusy(false)
      }
    },
    [basePath, storageKey, refreshJobs],
  )

  const cancel = useCallback(async () => {
    const jobId = job?.job_id
    if (!jobId) return
    setCancelling(true)
    try {
      const r = await fetch(`${basePath}/cancel/${jobId}`, { method: 'POST' })
      if (!r.ok) {
        const detail = await r.json().catch(() => ({}))
        setError(`Cancelación: ${normalizeErrorDetail(detail.detail, r.status)}`)
        return
      }
      const j = await r.json()
      settled.current = true
      stopPolling()
      writeStored(storageKey, null)
      setJob(j)
      refreshJobs()
    } catch (e: any) {
      setError(`Cancelación: ${e.message}`)
    } finally {
      setCancelling(false)
    }
  }, [basePath, storageKey, job?.job_id, stopPolling, refreshJobs])

  const loadHistoricalResult = useCallback(
    async (jobId: string) => {
      const token = ++historicalLoadTokenRef.current
      setError(null)
      setExpired(false)
      setReattachNotice(null)
      setResult(null)
      try {
        const r = await fetch(`${basePath}/result/${jobId}`)
        if (token !== historicalLoadTokenRef.current) return
        if (!r.ok) {
          const detail = await r.json().catch(() => ({}))
          throw new Error(normalizeErrorDetail(detail.detail, r.status))
        }
        const j = await r.json()
        if (token !== historicalLoadTokenRef.current) return
        setResult(j)
      } catch (e: any) {
        if (token !== historicalLoadTokenRef.current) return
        setError(`Resultado: ${e.message}`)
      }
    },
    [basePath],
  )

  const isRunning = job?.status === 'running'

  return {
    job,
    result,
    error,
    expired,
    reattachNotice,
    busy,
    cancelling,
    formError,
    setFormError,
    isRunning,
    startedAt,
    nowTick,
    jobs,
    jobsLoaded,
    jobsError,
    launch,
    cancel,
    refreshJobs,
    loadHistoricalResult,
  }
}

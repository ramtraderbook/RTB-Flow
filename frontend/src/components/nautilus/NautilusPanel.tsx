/**
 * NautilusPanel — dedicated backtester panel for the Nautilus engine.
 *
 * Thin orchestrator: owns the config object and the run lifecycle (launch,
 * poll, rehydrate), and composes the four presentational pieces —
 * ConfigForm (left), RunProgress + ResultsPanel (right), RunHistory (bottom).
 *
 * The polling and rehydration logic below encodes real bug fixes (see the
 * JD-referenced comments); it is preserved verbatim from the previous monolith.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import ConfigForm, { DEFAULT_CONFIG, applyPreset, type FormConfig } from './ConfigForm'
import RunProgress from './RunProgress'
import ResultsPanel from './ResultsPanel'
import RunHistory from './RunHistory'
import { PRESETS } from './nautilusDoctrine'
import {
  getStatus,
  getResult,
  listRuns,
  runBacktest,
  cancelRun,
  getDataRange,
  type RunRequest,
  type RunStatus,
  type RunResult,
  type DataRange,
} from './nautilusApi'

const POLL_INTERVAL_MS = 2000
const VALIDATION_PRESET = PRESETS.find((p) => p.id === 'validation')!

export default function NautilusPanel() {
  const [config, setConfig] = useState<FormConfig>(DEFAULT_CONFIG)
  const [dataRange, setDataRange] = useState<DataRange | null>(null)
  // FIX-1: a failed getDataRange() must be DISTINGUISHABLE from success. When the
  // day list could not be loaded, coverage is unknown and the trust preview must
  // not claim VALIDATED-certain-clean. Defaults true (= current behavior).
  const [coverageKnown, setCoverageKnown] = useState(true)

  const [runId, setRunId] = useState<string | null>(null)
  const [runStatus, setRunStatus] = useState<RunStatus | null>(null)
  const [result, setResult] = useState<RunResult | null>(null)
  const [launchError, setLaunchError] = useState<string | null>(null)
  const [launching, setLaunching] = useState(false)
  const [runs, setRuns] = useState<RunStatus[]>([])

  const pollTimer = useRef<ReturnType<typeof setInterval> | null>(null)
  // Mirrors `runId` for use inside async callbacks (e.g. rehydrateActiveRun)
  // where a closed-over `runId` would be stale — see FIX 7 below.
  const runIdRef = useRef<string | null>(null)
  useEffect(() => {
    runIdRef.current = runId
  }, [runId])

  const patchConfig = useCallback((patch: Partial<FormConfig>) => {
    setConfig((prev) => ({ ...prev, ...patch }))
  }, [])

  const refreshRuns = useCallback(() => {
    listRuns()
      .then(setRuns)
      .catch(() => {})
  }, [])

  // Load data range + run history on mount.
  useEffect(() => {
    getDataRange()
      .then((dr) => {
        setDataRange(dr)
        // An empty day list is not proof of "no missing days" — a healthy
        // backend with data always returns days. Zero days means either the
        // archive is empty or the endpoint hit an OSError and returned its
        // fail-soft empty shape; either way coverage cannot be confirmed, so
        // the trust preview must not claim a certain VALIDATED (RA2-001).
        setCoverageKnown((dr?.available_days ?? 0) > 0)
      })
      .catch(() => {
        // Backend unreachable / 500 / missing dir — coverage is UNKNOWN, not empty.
        setDataRange(null)
        setCoverageKnown(false)
      })
    refreshRuns()
  }, [refreshRuns])

  // ── Polling ────────────────────────────────────────────────────────────────
  const startPolling = useCallback(
    (id: string) => {
      if (pollTimer.current) clearInterval(pollTimer.current)
      pollTimer.current = setInterval(async () => {
        try {
          const data = await getStatus(id)
          setRunStatus(data)
          if (data.status === 'done') {
            if (pollTimer.current) clearInterval(pollTimer.current)
            try {
              const rr = await getResult(id)
              setResult(rr)
            } catch {
              // result fetch failed — status still shows done
            }
            refreshRuns()
          } else if (data.status === 'error' || data.status === 'cancelled') {
            if (pollTimer.current) clearInterval(pollTimer.current)
            refreshRuns()
          }
        } catch {
          // network hiccup — keep polling
        }
      }, POLL_INTERVAL_MS)
    },
    [refreshRuns],
  )

  // Reattach to an active backend run after reload or a recovered UI crash.
  useEffect(() => {
    let cancelled = false

    async function rehydrateActiveRun() {
      try {
        const list = await listRuns()
        const active = Array.isArray(list)
          ? list.find((run) => run.status === 'running' || run.status === 'queued')
          : null
        // Guard (JD Round 3 B-2 FIX 7): re-check right before overwriting —
        // the user may have launched a run locally (handleRun → setRunId)
        // while this fetch was in flight. runIdRef always holds the latest
        // value (unlike a closed-over `runId`, which is stale by the time
        // this async callback resumes).
        if (!active || cancelled || runIdRef.current) return

        setRunId(active.run_id)
        setRunStatus(active)
        setResult(null)
        setLaunchError(null)
        startPolling(active.run_id)
      } catch {
        // Best-effort rehydration only; normal page usage must continue.
      }
    }

    rehydrateActiveRun()
    return () => {
      cancelled = true
    }
  }, [startPolling])

  useEffect(() => {
    return () => {
      if (pollTimer.current) clearInterval(pollTimer.current)
    }
  }, [])

  // ── Launch ─────────────────────────────────────────────────────────────────
  const handleRun = async (payload: RunRequest) => {
    setLaunchError(null)
    setResult(null)
    setRunStatus(null)
    setRunId(null)
    setLaunching(true)
    try {
      const data = await runBacktest(payload)
      setRunId(data.run_id)
      setRunStatus(data)
      startPolling(data.run_id)
    } catch (e) {
      setLaunchError((e as Error).message || 'No se pudo lanzar el run')
    } finally {
      setLaunching(false)
    }
  }

  const handleCancel = async () => {
    if (!runId) return
    try {
      await cancelRun(runId)
      setRunStatus((prev) => (prev ? { ...prev, status: 'cancelled' } : prev))
      if (pollTimer.current) clearInterval(pollTimer.current)
      refreshRuns()
    } catch (e) {
      // Run likely already finished server-side — keep polling so the user
      // sees the real outcome instead of a fake "cancelled".
      setLaunchError(`Could not cancel the run — it may have already finished. (${(e as Error).message})`)
    }
  }

  // Apply the honest-run preset without disturbing strategy/date/params.
  const handlePromote = () => {
    setConfig((prev) => applyPreset(prev, VALIDATION_PRESET))
  }

  const isRunning = runStatus?.status === 'running' || runStatus?.status === 'queued'
  const isDone = runStatus?.status === 'done'

  // Load a past run's result for viewing, keeping the current config intact.
  //
  // FIX-3: while a run is in flight, selecting another run from history used to
  // clobber the live state — it never cleared pollTimer, flipped isRunning off
  // (re-enabling RUN → double launch), repointed runId (so CANCEL would delete the
  // wrong run) and let the live poll overwrite the selected view. History browsing
  // is therefore DISABLED during an active run (RunHistory renders it inert with an
  // explanation); this guard is the belt-and-suspenders backstop.
  // `launching` is included because during the POST /run window runStatus is
  // null (so isRunning is momentarily false) while a run is about to become
  // live — selecting a history row there would still repoint runId (RA2-002).
  const browseLocked = isRunning || launching
  const handleSelectRun = async (id: string) => {
    if (browseLocked) return
    try {
      const snapshot = runs.find((r) => r.run_id === id)
      if (snapshot) setRunStatus(snapshot)
      const rr = await getResult(id)
      setResult(rr)
      setRunId(id)
    } catch (e) {
      setLaunchError(`Could not load run ${id}: ${(e as Error).message}`)
    }
  }

  return (
    <div
      className="bg-panel"
      style={{
        border: '1px solid var(--color-border)',
        borderRadius: 8,
        padding: 14,
        fontFamily: 'var(--font-mono)',
        fontSize: 12,
        color: 'var(--color-text)',
      }}
    >
      <div
        style={{
          fontWeight: 'bold',
          color: 'var(--color-text)',
          fontSize: 13,
          marginBottom: 12,
          display: 'flex',
          alignItems: 'center',
          gap: 8,
        }}
      >
        <span style={{ color: 'var(--color-focus-ring)' }}>N</span>
        <span>Nautilus Backtester</span>
        <span style={{ color: 'var(--color-text-muted)', fontWeight: 'normal', fontSize: 10 }}>
          modo precise • aggTrades tick a tick
        </span>
      </div>

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'minmax(300px, 34%) 1fr',
          gap: 14,
          alignItems: 'start',
        }}
      >
        {/* ── Left: configuration ─────────────────────────────────────── */}
        <ConfigForm
          config={config}
          onChange={patchConfig}
          onRun={handleRun}
          onCancel={handleCancel}
          isRunning={isRunning}
          launching={launching}
          dataRange={dataRange}
          coverageKnown={coverageKnown}
          launchError={launchError}
        />

        {/* ── Right: progress + results ───────────────────────────────── */}
        <div>
          {runStatus && <RunProgress status={runStatus} />}
          {isDone && result && <ResultsPanel result={result} onPromote={handlePromote} />}
          {!runStatus && !launchError && (
            <div style={{ color: 'var(--color-text-muted)', fontSize: 11, marginTop: 20, textAlign: 'center' }}>
              Configurá y corré un backtest para ver resultados.
            </div>
          )}
        </div>
      </div>

      {/* ── Run history ─────────────────────────────────────────────────── */}
      <div style={{ marginTop: 16 }}>
        <RunHistory
          runs={runs}
          activeRunId={runId}
          onSelect={handleSelectRun}
          onRefresh={refreshRuns}
          disabled={browseLocked}
        />
      </div>
    </div>
  )
}

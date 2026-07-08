/**
 * RobustnessPanel — tab switch (Familia A | WFO | Scenarios) + launch form +
 * poll state machine for the Paso 6 Robustness suite.
 *
 * Familia A (`/api/robustness/*`) keeps its exact original behavior —
 * lifecycle mirrors CachePanel.tsx: useState/useRef poll timer, API_BASE='',
 * setInterval(2000) while status==='running', stop + cleanup on terminal
 * state (done/error/404) or unmount.
 *
 * The WFO and Scenarios tabs (`/api/robustness/wfo/*` and
 * `/api/robustness/scenarios/*`) are each a clone of that exact state
 * machine, retargeted at their own endpoint group + result components.
 * Neither feed carries a cache flag — both WFO and Scenario runs MUST be a
 * fresh Replay Nautilus (`nautilus_trade_fill`), never Cribado (CLAUDE.md:
 * "Cribado NUNCA para PnL/WR").
 */
import { useState, useEffect, useRef } from 'react'
import VerdictBadge from './VerdictBadge'
import OverfitStatsCard from './OverfitStatsCard'
import MonteCarloFanChart from './MonteCarloFanChart'
import WfoFoldsTable from './WfoFoldsTable'
import SensitivityHeatmap from './SensitivityHeatmap'
import ScenarioStressTable from './ScenarioStressTable'
import { formatNumber, formatPnl } from '../../utils/formatNumber'

const API_BASE = ''
const POLL_INTERVAL_MS = 2000

const styles = {
  panel: {
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: 12,
    marginBottom: 8,
  },
  title: {
    color: '#9ca3af',
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    marginBottom: 10,
  },
  tabRow: { display: 'flex', gap: 6, marginBottom: 10 },
  tabBtn: (active: boolean) => ({
    background: active ? '#0ea5e9' : '#0f172a',
    border: '1px solid ' + (active ? '#0ea5e9' : '#374151'),
    borderRadius: 4,
    color: active ? 'white' : '#9ca3af',
    fontSize: 11,
    fontWeight: 'bold' as const,
    padding: '5px 10px',
    cursor: 'pointer',
  }),
  formRow: { display: 'flex', gap: 6, alignItems: 'center', marginBottom: 6, flexWrap: 'wrap' as const },
  label: { color: '#9ca3af', fontSize: 10, minWidth: 90 },
  input: {
    background: '#0f172a',
    border: '1px solid #374151',
    borderRadius: 4,
    color: '#e5e7eb',
    fontSize: 11,
    padding: '4px 6px',
    width: 140,
  },
  btn: {
    background: '#0ea5e9',
    border: 'none',
    borderRadius: 4,
    color: 'white',
    fontSize: 11,
    fontWeight: 'bold' as const,
    padding: '5px 10px',
    cursor: 'pointer',
  },
  fieldError: { color: '#fca5a5', fontSize: 10, marginTop: -2, marginBottom: 4 },
  banner: {
    color: '#fca5a5',
    background: 'rgba(220,38,38,0.08)',
    border: '1px solid #7f1d1d',
    borderRadius: 4,
    padding: '6px 10px',
    fontSize: 11,
    marginTop: 8,
  },
  expiredBanner: {
    color: '#fbbf24',
    background: 'rgba(251,191,36,0.08)',
    border: '1px solid #92400e',
    borderRadius: 4,
    padding: '6px 10px',
    fontSize: 11,
    marginTop: 8,
  },
  jobBox: {
    background: '#0f172a',
    border: '1px solid #1e3a5f',
    borderRadius: 4,
    padding: 8,
    marginTop: 8,
    fontSize: 10,
    color: '#9ca3af',
  },
  resultGrid: {
    display: 'flex',
    flexDirection: 'column' as const,
    gap: 10,
    marginTop: 10,
  },
  whatifCard: {
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: 12,
  },
  whatifRow: {
    display: 'flex',
    justifyContent: 'space-between' as const,
    fontSize: 11,
    marginBottom: 4,
  },
  // A1 (judgment-day round 2): small provenance line — exit_model/
  // execution_mode/validation_status are already echoed by the backend
  // (RunIdentity) but were never surfaced in the UI.
  provenance: {
    color: '#6b7280',
    fontSize: 10,
    marginTop: -4,
    marginBottom: 4,
  },
}

/**
 * Normalizes a FastAPI error `detail` field into a renderable string.
 * FastAPI's 422 validation errors return `detail` as an ARRAY of
 * `{loc, msg, type}` objects — rendering that array directly as a React
 * child crashes with "Objects are not valid as a React child". Other error
 * paths (e.g. HTTPException) return `detail` as a plain string.
 */
function normalizeErrorDetail(detail: unknown, status: number): string {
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

type Tab = 'familiaA' | 'wfo' | 'scenarios'

function FamiliaATab() {
  const [sourceDir, setSourceDir] = useState('')
  const [nTrials, setNTrials] = useState('')
  const [seed, setSeed] = useState('')
  const [nResamples, setNResamples] = useState('')
  const [nPermutations, setNPermutations] = useState('')
  const [capital, setCapital] = useState('')

  const [formError, setFormError] = useState<string | null>(null)
  const [job, setJob] = useState<any>(null)
  const [result, setResult] = useState<any>(null)
  const [error, setError] = useState<string | null>(null)
  const [expired, setExpired] = useState(false)
  const [busy, setBusy] = useState(false)

  const pollTimer = useRef<any>(null)

  const stopPolling = () => {
    if (pollTimer.current) {
      clearInterval(pollTimer.current)
      pollTimer.current = null
    }
  }

  const fetchResult = async (jobId: string) => {
    try {
      const r = await fetch(`${API_BASE}/api/robustness/result/${jobId}`)
      if (!r.ok) {
        const detail = await r.json().catch(() => ({}))
        throw new Error(detail.detail || `HTTP ${r.status}`)
      }
      const j = await r.json()
      setResult(j)
    } catch (e: any) {
      setError(`Result: ${e.message}`)
    }
  }

  const pollStatus = async (jobId: string) => {
    try {
      const r = await fetch(`${API_BASE}/api/robustness/status/${jobId}`)
      if (r.status === 404) {
        stopPolling()
        setExpired(true)
        setJob((prev: any) => (prev ? { ...prev, status: 'not_found' } : prev))
        return
      }
      if (!r.ok) {
        // A transient 5xx (or any other non-ok, non-404 response) must NOT
        // leave the form permanently locked: clear the running state so the
        // form becomes relaunchable, and surface a re-runnable error.
        stopPolling()
        setJob((prev: any) => (prev ? { ...prev, status: 'error' } : prev))
        setError(`Status: HTTP ${r.status} — polling failed; the backend may be unavailable. Please re-run.`)
        return
      }
      const j = await r.json()
      setJob(j)
      if (j.status === 'done') {
        stopPolling()
        await fetchResult(jobId)
      } else if (j.status === 'error') {
        stopPolling()
        setError(j.error || 'Robustness job failed')
      }
    } catch (e: any) {
      // A network-level failure (connection refused/reset, etc.) is the
      // realistic shape of a backend restart — it never reaches the 404
      // branch. Treat it the same way: stop polling, unlock the form, and
      // surface a re-runnable message.
      stopPolling()
      setJob((prev: any) => (prev ? { ...prev, status: 'error' } : prev))
      setError(`Status: ${e.message} — the backend may have restarted; please re-run.`)
    }
  }

  useEffect(() => {
    if (!job?.job_id || job.status !== 'running') return
    stopPolling()
    pollTimer.current = setInterval(() => pollStatus(job.job_id), POLL_INTERVAL_MS)
    return () => stopPolling()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.job_id, job?.status])

  useEffect(() => {
    return () => stopPolling()
  }, [])

  const handleLaunch = async () => {
    setFormError(null)
    setError(null)
    setExpired(false)
    setResult(null)

    if (!sourceDir.trim()) {
      setFormError('source_dir is required')
      return
    }
    if (nTrials === '' || Number.isNaN(Number(nTrials))) {
      setFormError('n_trials is required')
      return
    }
    // G7 (judgment-day round 1) — n_trials<2 saturates DSR to a degenerate
    // value (see stats/dsr.py's n_trials<2 guard). Block client-side before
    // even hitting the API's ge=2 pydantic validation.
    if (parseInt(nTrials, 10) < 2) {
      setFormError('n_trials must be >= 2 (DSR is degenerate/undefined below 2)')
      return
    }

    const body: any = {
      source_dir: sourceDir.trim(),
      n_trials: parseInt(nTrials, 10),
    }
    if (seed !== '') body.seed = parseInt(seed, 10)
    if (nResamples !== '') body.n_resamples = parseInt(nResamples, 10)
    if (nPermutations !== '') body.n_permutations = parseInt(nPermutations, 10)
    if (capital !== '') body.capital = parseFloat(capital)

    setBusy(true)
    try {
      const r = await fetch(`${API_BASE}/api/robustness/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!r.ok) {
        const detail = await r.json().catch(() => ({}))
        const msg = normalizeErrorDetail(detail.detail, r.status)
        if (r.status === 422) {
          setFormError(msg)
        } else {
          setError(msg)
        }
        return
      }
      const j = await r.json()
      setJob(j)
    } catch (e: any) {
      setError(`Launch: ${e.message}`)
    } finally {
      setBusy(false)
    }
  }

  const isRunning = job?.status === 'running'

  return (
    <>
      <div style={styles.formRow}>
        <span style={styles.label}>Source dir:</span>
        <input
          style={{ ...styles.input, width: 260 }}
          type="text"
          value={sourceDir}
          onChange={(e) => setSourceDir(e.target.value)}
          placeholder="results/momentum_long_2026-01-01_2026-06-30"
          disabled={isRunning}
        />
      </div>
      <div style={styles.formRow}>
        <span style={styles.label}>N trials:</span>
        <input
          style={styles.input}
          type="number"
          value={nTrials}
          onChange={(e) => setNTrials(e.target.value)}
          placeholder="required"
          disabled={isRunning}
        />
        <span style={styles.label}>Seed:</span>
        <input
          style={styles.input}
          type="number"
          value={seed}
          onChange={(e) => setSeed(e.target.value)}
          placeholder="42"
          disabled={isRunning}
        />
      </div>
      <div style={styles.formRow}>
        <span style={styles.label}>N resamples:</span>
        <input
          style={styles.input}
          type="number"
          value={nResamples}
          onChange={(e) => setNResamples(e.target.value)}
          placeholder="10000"
          disabled={isRunning}
        />
        <span style={styles.label}>N permutations:</span>
        <input
          style={styles.input}
          type="number"
          value={nPermutations}
          onChange={(e) => setNPermutations(e.target.value)}
          placeholder="10000"
          disabled={isRunning}
        />
      </div>
      <div style={styles.formRow}>
        <span style={styles.label}>Capital:</span>
        <input
          style={styles.input}
          type="number"
          value={capital}
          onChange={(e) => setCapital(e.target.value)}
          placeholder="optional"
          disabled={isRunning}
        />
      </div>

      {formError && <div style={styles.fieldError}>{formError}</div>}

      <div style={styles.formRow}>
        <button style={styles.btn} onClick={handleLaunch} disabled={busy || isRunning}>
          Run
        </button>
      </div>

      {job && (
        <div style={styles.jobBox}>
          job_id: {job.job_id} · status: {String(job.status).toUpperCase()}
        </div>
      )}

      {expired && (
        <div style={styles.expiredBanner}>
          Job not found — the backend may have restarted; please re-run.
        </div>
      )}

      {error && <div style={styles.banner}>{error}</div>}

      {result && (
        <div style={styles.resultGrid}>
          {result.run && (result.run.exit_model || result.run.execution_mode || result.run.validation_status) && (
            <div style={styles.provenance}>
              exit_model: {result.run.exit_model || 'N/A'} · execution_mode: {result.run.execution_mode || 'N/A'} ·
              {' '}validation_status: {result.run.validation_status || 'N/A'}
            </div>
          )}
          <VerdictBadge dsr={result.overfit_stats?.dsr ?? null} pbo={result.overfit_stats?.pbo ?? null} />
          <OverfitStatsCard overfitStats={result.overfit_stats || {}} />
          <MonteCarloFanChart montecarlo={result.montecarlo} />

          {result.whatif && (
            <div className="bg-panel" style={styles.whatifCard}>
              <div style={styles.title}>What-If Summary</div>
              <div style={styles.whatifRow}>
                <span style={{ color: '#6b7280' }}>Baseline PnL net</span>
                <span style={{ color: '#e5e7eb' }}>{formatPnl(result.whatif.baseline_pnl_net)}</span>
              </div>
              <div style={styles.whatifRow}>
                <span style={{ color: '#6b7280' }}>Ex-worst trade</span>
                <span style={{ color: '#e5e7eb' }}>{formatPnl(result.whatif.ex_worst_trade_pnl)}</span>
              </div>
              <div style={styles.whatifRow}>
                <span style={{ color: '#6b7280' }}>Ex-best trade</span>
                <span style={{ color: '#e5e7eb' }}>{formatPnl(result.whatif.ex_best_trade_pnl)}</span>
              </div>
              <div style={styles.whatifRow}>
                <span style={{ color: '#6b7280' }}>High fee (x{formatNumber(result.whatif.high_fee_multiplier, 1)})</span>
                <span style={{ color: '#e5e7eb' }}>{formatPnl(result.whatif.high_fee_pnl)}</span>
              </div>
              <div style={styles.whatifRow}>
                <span style={{ color: '#6b7280' }}>Missed signal</span>
                <span style={{ color: '#e5e7eb' }}>{formatPnl(result.whatif.missed_signal_pnl)}</span>
              </div>
            </div>
          )}
        </div>
      )}
    </>
  )
}

function WfoTab() {
  const [strategy, setStrategy] = useState('')
  const [fromDate, setFromDate] = useState('')
  const [toDate, setToDate] = useState('')
  const [kFolds, setKFolds] = useState('')
  const [isDays, setIsDays] = useState('')
  const [oosDays, setOosDays] = useState('')
  const [purgeDays, setPurgeDays] = useState('')
  const [embargoDays, setEmbargoDays] = useState('')
  const [nTrials, setNTrials] = useState('')
  const [seed, setSeed] = useState('')
  const [capital, setCapital] = useState('')
  const [leverage, setLeverage] = useState('')
  const [optimize, setOptimize] = useState(false)

  const [formError, setFormError] = useState<string | null>(null)
  const [job, setJob] = useState<any>(null)
  const [result, setResult] = useState<any>(null)
  const [error, setError] = useState<string | null>(null)
  const [expired, setExpired] = useState(false)
  const [busy, setBusy] = useState(false)

  const pollTimer = useRef<any>(null)

  const stopPolling = () => {
    if (pollTimer.current) {
      clearInterval(pollTimer.current)
      pollTimer.current = null
    }
  }

  const fetchResult = async (jobId: string) => {
    try {
      const r = await fetch(`${API_BASE}/api/robustness/wfo/result/${jobId}`)
      if (!r.ok) {
        const detail = await r.json().catch(() => ({}))
        throw new Error(detail.detail || `HTTP ${r.status}`)
      }
      const j = await r.json()
      setResult(j)
    } catch (e: any) {
      setError(`Result: ${e.message}`)
    }
  }

  const pollStatus = async (jobId: string) => {
    try {
      const r = await fetch(`${API_BASE}/api/robustness/wfo/status/${jobId}`)
      if (r.status === 404) {
        stopPolling()
        setExpired(true)
        setJob((prev: any) => (prev ? { ...prev, status: 'not_found' } : prev))
        return
      }
      if (!r.ok) {
        stopPolling()
        setJob((prev: any) => (prev ? { ...prev, status: 'error' } : prev))
        setError(`Status: HTTP ${r.status} — polling failed; the backend may be unavailable. Please re-run.`)
        return
      }
      const j = await r.json()
      setJob(j)
      if (j.status === 'done') {
        stopPolling()
        await fetchResult(jobId)
      } else if (j.status === 'error') {
        stopPolling()
        setError(j.error || 'WFO job failed')
      }
    } catch (e: any) {
      stopPolling()
      setJob((prev: any) => (prev ? { ...prev, status: 'error' } : prev))
      setError(`Status: ${e.message} — the backend may have restarted; please re-run.`)
    }
  }

  useEffect(() => {
    if (!job?.job_id || job.status !== 'running') return
    stopPolling()
    pollTimer.current = setInterval(() => pollStatus(job.job_id), POLL_INTERVAL_MS)
    return () => stopPolling()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.job_id, job?.status])

  useEffect(() => {
    return () => stopPolling()
  }, [])

  const handleLaunch = async () => {
    setFormError(null)
    setError(null)
    setExpired(false)
    setResult(null)

    if (!strategy.trim()) {
      setFormError('strategy is required')
      return
    }
    if (!fromDate.trim()) {
      setFormError('from is required')
      return
    }
    if (!toDate.trim()) {
      setFormError('to is required')
      return
    }

    const body: any = {
      strategy: strategy.trim(),
      from: fromDate.trim(),
      to: toDate.trim(),
    }
    if (kFolds !== '') body.k_folds = parseInt(kFolds, 10)
    if (isDays !== '') body.is_days = parseInt(isDays, 10)
    if (oosDays !== '') body.oos_days = parseInt(oosDays, 10)
    if (purgeDays !== '') body.purge_days = parseInt(purgeDays, 10)
    if (embargoDays !== '') body.embargo_days = parseInt(embargoDays, 10)
    if (nTrials !== '') body.n_trials = parseInt(nTrials, 10)
    if (seed !== '') body.seed = parseInt(seed, 10)
    if (capital !== '') body.capital = parseFloat(capital)
    if (leverage !== '') body.leverage = parseInt(leverage, 10)
    if (optimize) body.optimize = true

    setBusy(true)
    try {
      const r = await fetch(`${API_BASE}/api/robustness/wfo/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!r.ok) {
        const detail = await r.json().catch(() => ({}))
        const msg = normalizeErrorDetail(detail.detail, r.status)
        if (r.status === 422) {
          setFormError(msg)
        } else {
          setError(msg)
        }
        return
      }
      const j = await r.json()
      setJob(j)
    } catch (e: any) {
      setError(`Launch: ${e.message}`)
    } finally {
      setBusy(false)
    }
  }

  const isRunning = job?.status === 'running'

  return (
    <>
      <div style={styles.formRow}>
        <span style={styles.label}>Strategy:</span>
        <input
          style={styles.input}
          type="text"
          value={strategy}
          onChange={(e) => setStrategy(e.target.value)}
          placeholder="momentum_long"
          disabled={isRunning}
        />
      </div>
      <div style={styles.formRow}>
        <span style={styles.label}>From:</span>
        <input
          style={styles.input}
          type="text"
          value={fromDate}
          onChange={(e) => setFromDate(e.target.value)}
          placeholder="2026-01-01"
          disabled={isRunning}
        />
        <span style={styles.label}>To:</span>
        <input
          style={styles.input}
          type="text"
          value={toDate}
          onChange={(e) => setToDate(e.target.value)}
          placeholder="2026-06-30"
          disabled={isRunning}
        />
      </div>
      <div style={styles.formRow}>
        <span style={styles.label}>K folds:</span>
        <input style={styles.input} type="number" value={kFolds} onChange={(e) => setKFolds(e.target.value)} placeholder="optional" disabled={isRunning} />
        <span style={styles.label}>IS days:</span>
        <input style={styles.input} type="number" value={isDays} onChange={(e) => setIsDays(e.target.value)} placeholder="optional" disabled={isRunning} />
        <span style={styles.label}>OOS days:</span>
        <input style={styles.input} type="number" value={oosDays} onChange={(e) => setOosDays(e.target.value)} placeholder="optional" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <span style={styles.label}>Purge days:</span>
        <input style={styles.input} type="number" value={purgeDays} onChange={(e) => setPurgeDays(e.target.value)} placeholder="optional" disabled={isRunning} />
        <span style={styles.label}>Embargo days:</span>
        <input style={styles.input} type="number" value={embargoDays} onChange={(e) => setEmbargoDays(e.target.value)} placeholder="optional" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <span style={styles.label}>N trials:</span>
        <input style={styles.input} type="number" value={nTrials} onChange={(e) => setNTrials(e.target.value)} placeholder="optional" disabled={isRunning} />
        <span style={styles.label}>Seed:</span>
        <input style={styles.input} type="number" value={seed} onChange={(e) => setSeed(e.target.value)} placeholder="42" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <span style={styles.label}>Capital:</span>
        <input style={styles.input} type="number" value={capital} onChange={(e) => setCapital(e.target.value)} placeholder="optional" disabled={isRunning} />
        <span style={styles.label}>Leverage:</span>
        <input style={styles.input} type="number" step={1} min={1} value={leverage} onChange={(e) => setLeverage(e.target.value)} placeholder="optional" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <label style={{ ...styles.label, minWidth: 0, display: 'flex', alignItems: 'center', gap: 4 }}>
          <input
            type="checkbox"
            checked={optimize}
            onChange={(e) => setOptimize(e.target.checked)}
            disabled={isRunning}
          />
          Optimize (Optuna TPE)
        </label>
      </div>

      {formError && <div style={styles.fieldError}>{formError}</div>}

      <div style={styles.formRow}>
        <button style={styles.btn} onClick={handleLaunch} disabled={busy || isRunning}>
          Run
        </button>
      </div>

      {job && (
        <div style={styles.jobBox}>
          job_id: {job.job_id} · status: {String(job.status).toUpperCase()}
        </div>
      )}

      {expired && (
        <div style={styles.expiredBanner}>
          Job not found — the backend may have restarted; please re-run.
        </div>
      )}

      {error && <div style={styles.banner}>{error}</div>}

      {result && (
        <div style={styles.resultGrid}>
          <WfoFoldsTable report={result} />
          <SensitivityHeatmap folds={result.folds} />
        </div>
      )}
    </>
  )
}

function ScenariosTab() {
  const [strategy, setStrategy] = useState('')
  const [fromDate, setFromDate] = useState('')
  const [toDate, setToDate] = useState('')
  const [capital, setCapital] = useState('')
  const [leverage, setLeverage] = useState('')
  const [feesPct, setFeesPct] = useState('')
  const [slippagePct, setSlippagePct] = useState('')

  const [formError, setFormError] = useState<string | null>(null)
  const [job, setJob] = useState<any>(null)
  const [result, setResult] = useState<any>(null)
  const [error, setError] = useState<string | null>(null)
  const [expired, setExpired] = useState(false)
  const [busy, setBusy] = useState(false)

  const pollTimer = useRef<any>(null)

  const stopPolling = () => {
    if (pollTimer.current) {
      clearInterval(pollTimer.current)
      pollTimer.current = null
    }
  }

  const fetchResult = async (jobId: string) => {
    try {
      const r = await fetch(`${API_BASE}/api/robustness/scenarios/result/${jobId}`)
      if (!r.ok) {
        const detail = await r.json().catch(() => ({}))
        throw new Error(detail.detail || `HTTP ${r.status}`)
      }
      const j = await r.json()
      setResult(j)
    } catch (e: any) {
      setError(`Result: ${e.message}`)
    }
  }

  const pollStatus = async (jobId: string) => {
    try {
      const r = await fetch(`${API_BASE}/api/robustness/scenarios/status/${jobId}`)
      if (r.status === 404) {
        stopPolling()
        setExpired(true)
        setJob((prev: any) => (prev ? { ...prev, status: 'not_found' } : prev))
        return
      }
      if (!r.ok) {
        stopPolling()
        setJob((prev: any) => (prev ? { ...prev, status: 'error' } : prev))
        setError(`Status: HTTP ${r.status} — polling failed; the backend may be unavailable. Please re-run.`)
        return
      }
      const j = await r.json()
      setJob(j)
      if (j.status === 'done') {
        stopPolling()
        await fetchResult(jobId)
      } else if (j.status === 'error') {
        stopPolling()
        setError(j.error || 'Scenario job failed')
      }
    } catch (e: any) {
      stopPolling()
      setJob((prev: any) => (prev ? { ...prev, status: 'error' } : prev))
      setError(`Status: ${e.message} — the backend may have restarted; please re-run.`)
    }
  }

  useEffect(() => {
    if (!job?.job_id || job.status !== 'running') return
    stopPolling()
    pollTimer.current = setInterval(() => pollStatus(job.job_id), POLL_INTERVAL_MS)
    return () => stopPolling()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.job_id, job?.status])

  useEffect(() => {
    return () => stopPolling()
  }, [])

  const handleLaunch = async () => {
    setFormError(null)
    setError(null)
    setExpired(false)
    setResult(null)

    if (!strategy.trim()) {
      setFormError('strategy is required')
      return
    }
    if (!fromDate.trim()) {
      setFormError('from is required')
      return
    }
    if (!toDate.trim()) {
      setFormError('to is required')
      return
    }

    const body: any = {
      strategy: strategy.trim(),
      from: fromDate.trim(),
      to: toDate.trim(),
    }
    if (capital !== '') body.capital = parseFloat(capital)
    if (leverage !== '') body.leverage = parseInt(leverage, 10)
    if (feesPct !== '') body.fees_pct = parseFloat(feesPct)
    if (slippagePct !== '') body.slippage_pct = parseFloat(slippagePct)

    setBusy(true)
    try {
      const r = await fetch(`${API_BASE}/api/robustness/scenarios/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!r.ok) {
        const detail = await r.json().catch(() => ({}))
        const msg = normalizeErrorDetail(detail.detail, r.status)
        if (r.status === 422) {
          setFormError(msg)
        } else {
          setError(msg)
        }
        return
      }
      const j = await r.json()
      setJob(j)
    } catch (e: any) {
      setError(`Launch: ${e.message}`)
    } finally {
      setBusy(false)
    }
  }

  const isRunning = job?.status === 'running'

  return (
    <>
      <div style={styles.formRow}>
        <span style={styles.label}>Strategy:</span>
        <input
          style={styles.input}
          type="text"
          value={strategy}
          onChange={(e) => setStrategy(e.target.value)}
          placeholder="momentum_long"
          disabled={isRunning}
        />
      </div>
      <div style={styles.formRow}>
        <span style={styles.label}>From:</span>
        <input
          style={styles.input}
          type="text"
          value={fromDate}
          onChange={(e) => setFromDate(e.target.value)}
          placeholder="2026-01-01"
          disabled={isRunning}
        />
        <span style={styles.label}>To:</span>
        <input
          style={styles.input}
          type="text"
          value={toDate}
          onChange={(e) => setToDate(e.target.value)}
          placeholder="2026-06-30"
          disabled={isRunning}
        />
      </div>
      <div style={styles.formRow}>
        <span style={styles.label}>Capital:</span>
        <input style={styles.input} type="number" value={capital} onChange={(e) => setCapital(e.target.value)} placeholder="optional" disabled={isRunning} />
        <span style={styles.label}>Leverage:</span>
        <input style={styles.input} type="number" step={1} min={1} value={leverage} onChange={(e) => setLeverage(e.target.value)} placeholder="optional" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <span style={styles.label}>Fees %:</span>
        <input style={styles.input} type="number" value={feesPct} onChange={(e) => setFeesPct(e.target.value)} placeholder="optional" disabled={isRunning} />
        <span style={styles.label}>Slippage %:</span>
        <input style={styles.input} type="number" value={slippagePct} onChange={(e) => setSlippagePct(e.target.value)} placeholder="optional" disabled={isRunning} />
      </div>

      {formError && <div style={styles.fieldError}>{formError}</div>}

      <div style={styles.formRow}>
        <button style={styles.btn} onClick={handleLaunch} disabled={busy || isRunning}>
          Run
        </button>
      </div>

      {job && (
        <div style={styles.jobBox}>
          job_id: {job.job_id} · status: {String(job.status).toUpperCase()}
        </div>
      )}

      {expired && (
        <div style={styles.expiredBanner}>
          Job not found — the backend may have restarted; please re-run.
        </div>
      )}

      {error && <div style={styles.banner}>{error}</div>}

      {result && (
        <div style={styles.resultGrid}>
          <ScenarioStressTable report={result} />
        </div>
      )}
    </>
  )
}

function RobustnessPanel() {
  const [activeTab, setActiveTab] = useState<Tab>('familiaA')

  return (
    <div className="bg-panel" style={styles.panel}>
      <div style={styles.title}>Robustness Analysis</div>

      <div style={styles.tabRow}>
        <button style={styles.tabBtn(activeTab === 'familiaA')} onClick={() => setActiveTab('familiaA')}>
          Familia A
        </button>
        <button style={styles.tabBtn(activeTab === 'wfo')} onClick={() => setActiveTab('wfo')}>
          WFO
        </button>
        <button style={styles.tabBtn(activeTab === 'scenarios')} onClick={() => setActiveTab('scenarios')}>
          Scenarios
        </button>
      </div>

      {/*
        A6 (judgment-day): tabs stay MOUNTED and are hidden via CSS
        (display:none) instead of conditionally rendered — unmounting a tab
        on switch would drop its `job`/`result`/form state, making a
        multi-hour WFO/Scenarios subprocess unreachable from the UI after
        the user tabs away and back. An idle tab (no job launched) has no
        poll timer running, so hiding it has no side effect.
      */}
      <div data-testid="tab-panel-familiaA" style={{ display: activeTab === 'familiaA' ? 'block' : 'none' }}>
        <FamiliaATab />
      </div>
      <div data-testid="tab-panel-wfo" style={{ display: activeTab === 'wfo' ? 'block' : 'none' }}>
        <WfoTab />
      </div>
      <div data-testid="tab-panel-scenarios" style={{ display: activeTab === 'scenarios' ? 'block' : 'none' }}>
        <ScenariosTab />
      </div>
    </div>
  )
}

export default RobustnessPanel

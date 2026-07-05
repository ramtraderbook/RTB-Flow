/**
 * RobustnessPanel — launch form + poll state machine for the Paso 6
 * Familia A robustness analysis (`/api/robustness/*`).
 *
 * Lifecycle mirrors CachePanel.tsx: useState/useRef poll timer, API_BASE='',
 * setInterval(2000) while status==='running', stop + cleanup on terminal
 * state (done/error/404) or unmount.
 */
import { useState, useEffect, useRef } from 'react'
import VerdictBadge from './VerdictBadge'
import OverfitStatsCard from './OverfitStatsCard'
import MonteCarloFanChart from './MonteCarloFanChart'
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

function RobustnessPanel() {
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
    <div className="bg-panel" style={styles.panel}>
      <div style={styles.title}>Robustness Analysis (Familia A)</div>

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
    </div>
  )
}

export default RobustnessPanel

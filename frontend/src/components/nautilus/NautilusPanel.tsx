/**
 * NautilusPanel — dedicated backtester panel for the Nautilus engine.
 *
 * Layout: 2-column (form left, results right).
 * Tabs (left column):
 *   - "Saved Strategy" — original dropdown mode.
 *   - "YAML Direct"    — paste raw YAML, validate, then run.
 *
 * API calls: /api/nautilus/backtest/* (same origin as backend).
 * No state management library — local useState for simplicity.
 */

import { useState, useEffect, useRef, useCallback } from 'react'
import TradesDetailTable from './TradesDetailTable'
import { tradesToCsv, metricsToJson, downloadBlob } from '../../utils/exportNautilus'
import { formatNumber, formatPnl, formatPct } from '../../utils/formatNumber'
import { numericParamsValid } from '../../utils/numericGuards'

// ── Styles ────────────────────────────────────────────────────────────────────

const S: Record<string, any> = {
  wrap: {
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: '14px',
    fontFamily: 'monospace',
    fontSize: 12,
    color: '#e5e7eb',
  },
  title: {
    fontWeight: 'bold',
    color: '#f9fafb',
    fontSize: 13,
    marginBottom: 12,
    display: 'flex',
    alignItems: 'center',
    gap: 8,
  },
  // Tab bar
  tabBar: {
    display: 'flex',
    gap: 0,
    marginBottom: 10,
    borderBottom: '1px solid #1f2937',
  },
  tab: (active: boolean) => ({
    padding: '5px 12px',
    fontSize: 11,
    fontFamily: 'monospace',
    cursor: 'pointer',
    border: 'none',
    borderBottom: active ? '2px solid #818cf8' : '2px solid transparent',
    background: 'transparent',
    color: active ? '#818cf8' : '#6b7280',
    fontWeight: active ? 'bold' : 'normal',
    letterSpacing: '0.05em',
    marginBottom: '-1px',
    transition: 'color 0.15s',
  }),
  section: {
    marginTop: 10,
    marginBottom: 6,
    color: '#9ca3af',
    fontSize: 11,
    borderBottom: '1px solid #1f2937',
    paddingBottom: 3,
    letterSpacing: '0.06em',
  },
  label: { color: '#6b7280', marginBottom: 3, fontSize: 11 },
  input: {
    background: '#0f172a',
    border: '1px solid #374151',
    borderRadius: 4,
    color: '#e5e7eb',
    padding: '4px 8px',
    fontFamily: 'monospace',
    fontSize: 12,
    outline: 'none',
    width: '100%',
    boxSizing: 'border-box',
  },
  select: {
    background: '#0f172a',
    border: '1px solid #374151',
    borderRadius: 4,
    color: '#e5e7eb',
    padding: '4px 8px',
    fontFamily: 'monospace',
    fontSize: 12,
    outline: 'none',
    cursor: 'pointer',
    width: '100%',
    boxSizing: 'border-box',
  },
  // YAML textarea
  yamlTextarea: (disabled: boolean) => ({
    background: '#0a0f1a',
    border: '1px solid #374151',
    borderRadius: 4,
    color: '#c8d3f5',
    padding: '8px',
    fontFamily: 'monospace',
    fontSize: 11,
    outline: 'none',
    width: '100%',
    boxSizing: 'border-box',
    resize: 'vertical',
    minHeight: 180,
    lineHeight: 1.5,
    opacity: disabled ? 0.5 : 1,
  }),
  // Small action buttons row (COPY / PASTE / CLEAR / VALIDATE)
  yamlBtnRow: {
    display: 'flex',
    gap: 6,
    marginBottom: 6,
    flexWrap: 'wrap',
  },
  btnSmall: (color?: string) => ({
    padding: '3px 10px',
    borderRadius: 4,
    border: `1px solid ${color || '#374151'}`,
    background: 'transparent',
    color: color || '#9ca3af',
    fontFamily: 'monospace',
    fontSize: 11,
    cursor: 'pointer',
    letterSpacing: '0.05em',
  }),
  // Validation result badge
  validBadge: (valid: boolean) => ({
    display: 'inline-block',
    padding: '2px 8px',
    borderRadius: 4,
    fontSize: 10,
    fontWeight: 'bold',
    letterSpacing: '0.08em',
    marginLeft: 8,
    border: `1px solid ${valid ? '#14532d' : '#7f1d1d'}`,
    background: valid ? '#052e16' : '#450a0a',
    color: valid ? '#4ade80' : '#f87171',
  }),
  validationBox: {
    background: '#0f172a',
    border: '1px solid #1f2937',
    borderRadius: 4,
    padding: '6px 8px',
    fontSize: 10,
    marginTop: 6,
    maxHeight: 100,
    overflowY: 'auto',
  },
  banner: (kind: string) => {
    const colors = {
      danger: { bg: '#450a0a', border: '#7f1d1d', color: '#fca5a5' },
      warn: { bg: '#422006', border: '#92400e', color: '#fbbf24' },
      info: { bg: '#172554', border: '#1d4ed8', color: '#93c5fd' },
    }
    const c = colors[kind] || colors.info
    return {
      marginTop: 8,
      padding: '6px 8px',
      borderRadius: 4,
      border: `1px solid ${c.border}`,
      background: c.bg,
      color: c.color,
      fontSize: 10,
      lineHeight: 1.4,
      whiteSpace: 'pre-wrap',
    }
  },
  tag: (kind: string) => {
    const colors = {
      ok: { bg: '#052e16', border: '#14532d', color: '#4ade80' },
      warn: { bg: '#422006', border: '#92400e', color: '#fbbf24' },
      danger: { bg: '#450a0a', border: '#7f1d1d', color: '#f87171' },
      info: { bg: '#172554', border: '#1d4ed8', color: '#93c5fd' },
    }
    const c = colors[kind] || colors.info
    return {
      display: 'inline-block',
      padding: '2px 6px',
      borderRadius: 4,
      border: `1px solid ${c.border}`,
      background: c.bg,
      color: c.color,
      fontSize: 10,
      fontWeight: 'bold',
      letterSpacing: '0.05em',
    }
  },
  row: { display: 'flex', gap: 8, marginBottom: 8, flexWrap: 'wrap' },
  col: { flex: 1, minWidth: 80 },
  btnRun: (disabled: boolean) => ({
    width: '100%',
    padding: '8px 0',
    borderRadius: 4,
    border: 'none',
    background: disabled ? '#1f2937' : '#2563eb',
    color: disabled ? '#4b5563' : '#fff',
    fontFamily: 'monospace',
    fontSize: 12,
    fontWeight: 'bold',
    cursor: disabled ? 'not-allowed' : 'pointer',
    letterSpacing: '0.06em',
    marginTop: 10,
  }),
  btnCancel: {
    width: '100%',
    padding: '6px 0',
    borderRadius: 4,
    border: '1px solid #7f1d1d',
    background: 'transparent',
    color: '#f87171',
    fontFamily: 'monospace',
    fontSize: 11,
    cursor: 'pointer',
    letterSpacing: '0.06em',
    marginTop: 6,
  },
  statusBadge: (status: string) => {
    const colors = {
      idle:      { bg: '#1f2937', color: '#6b7280', border: '#374151' },
      queued:    { bg: '#1e3a5f', color: '#93c5fd', border: '#1d4ed8' },
      running:   { bg: '#1e1b4b', color: '#a78bfa', border: '#4c1d95' },
      done:      { bg: '#052e16', color: '#4ade80', border: '#14532d' },
      error:     { bg: '#450a0a', color: '#f87171', border: '#7f1d1d' },
      cancelled: { bg: '#431407', color: '#fb923c', border: '#7c2d12' },
    }
    const c = colors[status] || colors.idle
    return {
      display: 'inline-block',
      padding: '2px 8px',
      borderRadius: 4,
      border: `1px solid ${c.border}`,
      background: c.bg,
      color: c.color,
      fontSize: 10,
      fontWeight: 'bold',
      letterSpacing: '0.1em',
    }
  },
  progressBar: () => ({
    height: 4,
    borderRadius: 2,
    background: '#1f2937',
    overflow: 'hidden',
    marginTop: 4,
    position: 'relative',
  }),
  progressFill: (pct: number) => ({
    height: '100%',
    width: `${pct}%`,
    background: pct < 100 ? '#4c1d95' : '#14532d',
    transition: 'width 0.5s ease',
  }),
  logBox: {
    background: '#0f172a',
    border: '1px solid #1f2937',
    borderRadius: 4,
    padding: '6px 8px',
    fontSize: 10,
    color: '#64748b',
    whiteSpace: 'pre-wrap',
    maxHeight: 140,
    overflowY: 'auto',
    fontFamily: 'monospace',
    lineHeight: 1.5,
    marginTop: 8,
  },
  metricsGrid: {
    display: 'grid',
    gridTemplateColumns: 'repeat(2, 1fr)',
    gap: '6px 12px',
    marginTop: 8,
  },
  metricItem: {
    display: 'flex',
    flexDirection: 'column',
  },
  metricLabel: { color: '#6b7280', fontSize: 10 },
  metricValue: (positive: boolean | null) => ({
    color: positive === null ? '#e5e7eb' : positive ? '#4ade80' : '#f87171',
    fontWeight: 'bold',
    fontSize: 12,
  }),
  equityChart: {
    width: '100%',
    height: 80,
    marginTop: 8,
  },
}

// ── Sub-components ────────────────────────────────────────────────────────────

function MetricItem({ label, value, signed = false, decimals = 2, suffix = '' }: { label: string; value: any; signed?: boolean; decimals?: number; suffix?: string }) {
  const numVal = typeof value === 'number' ? value : parseFloat(value)
  const isPositive = signed ? (numVal > 0 ? true : numVal < 0 ? false : null) : null
  let display = '—'
  if (value !== null && value !== undefined && !isNaN(numVal)) {
    const prefix = signed && numVal > 0 ? '+' : ''
    display = `${prefix}${formatNumber(numVal, decimals)}${suffix}`
  }
  return (
    <div style={S.metricItem}>
      <span style={S.metricLabel}>{label}</span>
      <span style={S.metricValue(isPositive)}>{display}</span>
    </div>
  )
}

function EquityCurveChart({ equity }: { equity: any[] }) {
  if (!equity || equity.length < 2) return null

  const values = equity.map((e) => (typeof e === 'number' ? e : e?.equity ?? e))
  const min = Math.min(...values)
  const max = Math.max(...values)
  const range = max - min || 1

  const W = 400
  const H = 70
  const pts = values.map((v, i) => {
    const x = (i / (values.length - 1)) * W
    const y = H - ((v - min) / range) * H
    return `${x.toFixed(1)},${y.toFixed(1)}`
  })
  const polyline = pts.join(' ')
  const lastVal = values[values.length - 1]
  const firstVal = values[0]
  const isPositive = lastVal >= firstVal

  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      style={S.equityChart}
      preserveAspectRatio="none"
    >
      <polyline
        points={polyline}
        fill="none"
        stroke={isPositive ? '#4ade80' : '#f87171'}
        strokeWidth="1.5"
      />
    </svg>
  )
}

// ── Main component ────────────────────────────────────────────────────────────

const API_BASE = '/api/nautilus/backtest'
const POLL_INTERVAL_MS = 2000

export default function NautilusPanel() {
  // ── Tab state ──────────────────────────────────────────────────────────────
  const [activeTab, setActiveTab] = useState('saved') // 'saved' | 'yaml'

  // ── Saved-strategy form state ──────────────────────────────────────────────
  const [strategies, setStrategies] = useState<string[]>([])
  const [strategy, setStrategy] = useState('')

  // ── YAML-direct form state ─────────────────────────────────────────────────
  const [yamlContent, setYamlContent] = useState('')
  const [validationResult, setValidationResult] = useState<any>(null) // {valid, errors, warnings, strategy_name}
  const [validating, setValidating] = useState(false)

  // ── Shared date/params ─────────────────────────────────────────────────────
  const [dateFrom, setDateFrom] = useState('2026-03-10')
  const [dateTo, setDateTo] = useState('2026-03-10')
  const [capital, setCapital] = useState('500')
  const [leverage, setLeverage] = useState('5')
  const [slippagePct, setSlippagePct] = useState('0.01')
  const [feesPct, setFeesPct] = useState('0.055')
  const [executionMode, setExecutionMode] = useState('nautilus_trade_fill')
  const [plannerMode, setPlannerMode] = useState('warn')
  const [maxTicks, setMaxTicks] = useState('')
  const DEFAULT_NAUTILUS_CACHE_DIR = 'data/nautilus_indicator_cache/btcusdt_precise'
  const [cacheMode, setCacheMode] = useState('none')
  const [cacheDir, setCacheDir] = useState(DEFAULT_NAUTILUS_CACHE_DIR)

  // ── Run state ──────────────────────────────────────────────────────────────
  const [runId, setRunId] = useState<string | null>(null)
  const [runStatus, setRunStatus] = useState<any>(null)
  const [result, setResult] = useState<any>(null)
  const [error, setError] = useState<string | null>(null)
  const [launching, setLaunching] = useState(false)

  const pollTimer = useRef<ReturnType<typeof setInterval> | null>(null)
  const logBoxRef = useRef<HTMLDivElement | null>(null)
  // Mirrors `runId` for use inside async callbacks (e.g. rehydrateActiveRun)
  // where a closed-over `runId` would be stale — see FIX 7 below.
  const runIdRef = useRef<string | null>(null)
  useEffect(() => { runIdRef.current = runId }, [runId])

  // Load strategies on mount
  useEffect(() => {
    fetch(`${API_BASE}/strategies`)
      .then((r) => r.json())
      .then((data) => {
        const list = data.strategies || []
        setStrategies(list)
        if (list.length > 0 && !strategy) setStrategy(list[0])
      })
      .catch(() => {})
  }, [])

  // Auto-scroll log box
  useEffect(() => {
    if (logBoxRef.current) {
      logBoxRef.current.scrollTop = logBoxRef.current.scrollHeight
    }
  }, [runStatus?.log_tail])

  // Polling
  const startPolling = useCallback((id) => {
    if (pollTimer.current) clearInterval(pollTimer.current)
    pollTimer.current = setInterval(async () => {
      try {
        const r = await fetch(`${API_BASE}/runs/${id}/status`)
        if (!r.ok) throw new Error(`Status request failed: ${r.status}`)
        const data = await r.json()
        setRunStatus(data)
        if (data.status === 'done') {
          clearInterval(pollTimer.current)
          const rr = await fetch(`${API_BASE}/runs/${id}/result`)
          if (rr.ok) {
            const rd = await rr.json()
            setResult(rd)
          }
        } else if (data.status === 'error' || data.status === 'cancelled') {
          clearInterval(pollTimer.current)
        }
      } catch (e) {
        // network hiccup — keep polling
      }
    }, POLL_INTERVAL_MS)
  }, [])

  // Reattach to an active backend run after reload or a recovered UI crash.
  useEffect(() => {
    let cancelled = false

    async function rehydrateActiveRun() {
      try {
        const r = await fetch(`${API_BASE}/runs`)
        if (!r.ok) return
        const runs = await r.json()
        const active = Array.isArray(runs)
          ? runs.find((run) => run.status === 'running' || run.status === 'queued')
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
        setError(null)
        startPolling(active.run_id)
      } catch (e) {
        // Best-effort rehydration only; normal page usage must continue.
      }
    }

    rehydrateActiveRun()
    return () => { cancelled = true }
  }, [startPolling])

  useEffect(() => {
    return () => { if (pollTimer.current) clearInterval(pollTimer.current) }
  }, [])

  // ── YAML helpers ───────────────────────────────────────────────────────────

  const handleYamlCopy = () => {
    if (yamlContent) navigator.clipboard.writeText(yamlContent).catch(() => {})
  }

  const handleYamlPaste = () => {
    navigator.clipboard.readText()
      .then((text) => {
        setYamlContent(text)
        setValidationResult(null)
      })
      .catch(() => {
        setError('Clipboard read failed — paste manually into the textarea.')
      })
  }

  const handleYamlClear = () => {
    setYamlContent('')
    setValidationResult(null)
  }

  const handleValidate = async () => {
    if (!yamlContent.trim()) return
    setValidating(true)
    setValidationResult(null)
    try {
      const resp = await fetch(`${API_BASE}/validate-yaml`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ yaml_content: yamlContent }),
      })
      const data = await resp.json()
      setValidationResult(data)
    } catch (e) {
      setValidationResult({ valid: false, errors: [`Network error: ${e.message}`], warnings: [], strategy_name: null })
    } finally {
      setValidating(false)
    }
  }

  // ── Run handler ────────────────────────────────────────────────────────────

  const handleRun = async () => {
    setError(null)
    setResult(null)
    setRunStatus(null)
    setRunId(null)
    setLaunching(true)

    let body
    if (activeTab === 'saved') {
      body = { strategy }
    } else {
      body = { yaml_content: yamlContent }
    }

    body = {
      ...body,
      date_from: dateFrom,
      date_to: dateTo,
      capital: parseFloat(capital),
      leverage: parseInt(leverage, 10),
      slippage_pct: parseFloat(slippagePct),
      fees_pct: parseFloat(feesPct),
      execution_mode: executionMode,
      planner_mode: plannerMode,
      max_ticks: maxTicks ? parseInt(maxTicks, 10) : null,
      cache_mode: cacheMode,
    }

    if (cacheMode === 'nautilus_native' && cacheDir.trim()) {
      body.cache_dir = cacheDir.trim()
    }

    try {
      const resp = await fetch(`${API_BASE}/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      const data = await resp.json()
      if (!resp.ok) {
        // detail may be a string or an object {message, errors, warnings}
        const detail = data.detail
        if (typeof detail === 'object' && detail !== null) {
          setError(
            `${detail.message || 'Error'}\n` +
            (detail.errors || []).map((e) => `  • ${e}`).join('\n')
          )
        } else {
          setError(detail || 'Failed to launch run')
        }
        return
      }
      setRunId(data.run_id)
      setRunStatus(data)
      startPolling(data.run_id)
    } catch (e) {
      setError(`Network error: ${e.message}`)
    } finally {
      setLaunching(false)
    }
  }

  const handleCancel = async () => {
    if (!runId) return
    try {
      const r = await fetch(`${API_BASE}/runs/${runId}`, { method: 'DELETE' })
      if (r.ok) {
        setRunStatus((prev) => prev ? { ...prev, status: 'cancelled' } : prev)
        if (pollTimer.current) clearInterval(pollTimer.current)
      } else {
        // Run likely already finished server-side (404/409) — keep polling
        // so the user sees the real outcome instead of a fake "cancelled".
        setError('No se pudo cancelar la corrida — puede que ya haya terminado.')
      }
    } catch (e) {
      setError(`Network error al cancelar: ${e.message}`)
    }
  }

  const isRunning = runStatus?.status === 'running' || runStatus?.status === 'queued'
  const cacheModeIncompatible =
    cacheMode === 'nautilus_native' && executionMode !== 'compat_fixed_slippage'
  const isDone = runStatus?.status === 'done'
  const isError = runStatus?.status === 'error'

  // Run button disabled logic depends on active tab
  const yamlRunReady = activeTab === 'yaml' && yamlContent.trim() && validationResult?.valid
  const savedRunReady = activeTab === 'saved' && strategy
  // FIX 1: numeric params (capital/leverage/slippage/fees) must be finite and
  // in-range before allowing RUN — an empty field parses to NaN, which
  // JSON.stringify serializes as `null` and sends invalid config to the backend.
  const numericParamsOk = numericParamsValid({ capital, leverage, slippagePct, feesPct })
  // FIX 3: inverted date range (From > To) must block RUN, no auto-swap.
  const dateRangeInverted = Boolean(dateFrom) && Boolean(dateTo) && dateFrom > dateTo
  const runDisabled =
    launching ||
    isRunning ||
    (!yamlRunReady && !savedRunReady) ||
    !numericParamsOk ||
    cacheModeIncompatible ||
    dateRangeInverted

  const m = result?.metrics || {}
  const resultExecutionMode = result?.execution_mode || m.execution_mode || executionMode
  const actorWarning = result?.actor_plan?.warning || m.actor_plan?.warning
  const validationStatus = result?.validation_status || m.validation_status
  const cacheStats = result?.cache_stats || m.cache_stats
  const cacheSource = result?.cache_source || m.cache_source
  const cacheCoverage = cacheStats
    ? (cacheStats.days_cached != null
      ? `${cacheStats.days_cached} / ${cacheStats.days_total} days`
      : cacheStats.validated_dates?.length != null
        ? `${cacheStats.validated_dates.length}/${cacheStats.requested_dates?.length ?? '?'} days`
        : null)
    : null
  const cacheBadge = cacheSource && cacheSource !== 'none'
    ? cacheSource === 'nautilus_native'
      ? `Nautilus-native (SCREENING)${cacheCoverage ? ' · ' + cacheCoverage : ''}${cacheStats?.elapsed_s != null ? ' · ' + cacheStats.elapsed_s + 's' : ''}`
      : `Cache: ${cacheSource}`
    : null
  const cacheTooltip = cacheSource && cacheSource !== 'none' && cacheStats
    ? [
        `cache_source: ${cacheSource}`,
        `cache_mode: ${cacheStats.cache_mode ?? 'N/A'}`,
        cacheStats.warmup_days?.length
          ? `warmup_days: ${cacheStats.warmup_days.join(', ')}`
          : null,
        cacheStats.validated_dates?.length
          ? `validated_dates: ${cacheStats.validated_dates.join(', ')}`
          : null,
        cacheStats.missing_dates?.length
          ? `missing_dates: ${cacheStats.missing_dates.join(', ')}`
          : null,
        cacheStats.requested_dates?.length
          ? `requested_dates: ${cacheStats.requested_dates.join(', ')}`
          : null,
        cacheStats.elapsed_s != null
          ? `elapsed_s: ${cacheStats.elapsed_s}`
          : null,
      ].filter(Boolean).join('\n')
    : null
  const resultClass = result?.result_class || m.result_class
  const gateStatus = result?.gate_status || m.gate_status
  const gateMetadata = result?.gate_metadata || m.gate_metadata
  const failedGates = gateMetadata?.failed_gates

  const handleExportCsv = () => {
    const csv = tradesToCsv(result?.trades || [])
    const strat = result?.strategy || 'backtest'
    downloadBlob(`${strat}_trades.csv`, csv, 'text/csv')
  }

  const handleExportJson = () => {
    const json = metricsToJson(result?.metrics || {})
    const strat = result?.strategy || 'backtest'
    downloadBlob(`${strat}_metrics.json`, json, 'application/json')
  }

  return (
    <div className="bg-panel" style={S.wrap}>
      <div style={S.title}>
        <span style={{ color: '#818cf8' }}>N</span>
        <span>Nautilus Backtester</span>
        <span style={{ color: '#374151', fontWeight: 'normal', fontSize: 10 }}>
          precise mode • aggTrades tick-by-tick
        </span>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(260px, 38%) 1fr', gap: 12, alignItems: 'start' }}>

        {/* ── Left: Form ──────────────────────────────────────────────── */}
        <div>
          {/* Tab bar */}
          <div style={S.tabBar}>
            <button style={S.tab(activeTab === 'saved')} onClick={() => setActiveTab('saved')}>
              Saved Strategy
            </button>
            <button style={S.tab(activeTab === 'yaml')} onClick={() => setActiveTab('yaml')}>
              YAML Direct
            </button>
          </div>

          {/* ── Tab: Saved Strategy ───────────────────────── */}
          {activeTab === 'saved' && (
            <>
              <div style={S.section}>STRATEGY</div>
              <div style={{ marginBottom: 8 }}>
                <div style={S.label}>Strategy</div>
                <select
                  style={S.select}
                  value={strategy}
                  onChange={(e) => setStrategy(e.target.value)}
                  disabled={isRunning}
                >
                  {strategies.length === 0 && (
                    <option value="">Loading...</option>
                  )}
                  {strategies.map((s) => (
                    <option key={s} value={s}>{s}</option>
                  ))}
                </select>
              </div>
            </>
          )}

          {/* ── Tab: YAML Direct ─────────────────────────── */}
          {activeTab === 'yaml' && (
            <>
              <div style={S.section}>
                YAML STRATEGY
                {validationResult && (
                  <span style={S.validBadge(validationResult.valid)}>
                    {validationResult.valid ? 'VALID' : 'INVALID'}
                  </span>
                )}
              </div>

              {/* Action buttons */}
              <div style={S.yamlBtnRow}>
                <button style={S.btnSmall('#818cf8')} onClick={handleYamlPaste} disabled={isRunning}>
                  PASTE
                </button>
                <button style={S.btnSmall()} onClick={handleYamlCopy} disabled={!yamlContent}>
                  COPY
                </button>
                <button style={S.btnSmall('#f87171')} onClick={handleYamlClear} disabled={isRunning || !yamlContent}>
                  CLEAR
                </button>
                <button
                  style={S.btnSmall('#fbbf24')}
                  onClick={handleValidate}
                  disabled={isRunning || !yamlContent.trim() || validating}
                >
                  {validating ? 'VALIDATING...' : 'VALIDATE YAML'}
                </button>
              </div>

              {/* Textarea */}
              <textarea
                style={S.yamlTextarea(isRunning)}
                value={yamlContent}
                onChange={(e) => {
                  setYamlContent(e.target.value)
                  setValidationResult(null)
                }}
                placeholder={'name: my_strategy\ndirection: LONG\nrequired_conditions:\n  - module: general\n    indicator: vwap_position_5m\n    operator: "=="\n    value: "above"\n    description: Price above VWAP\nexit_config:\n  stop_loss:\n    type: pct_from_entry\n    value: 0.5\nposition_size:\n  sizing_mode: fixed_usd\n  fixed_usd_amount: 100'}
                disabled={isRunning}
                spellCheck={false}
              />

              {/* Validation result */}
              {validationResult && (
                <div style={S.validationBox}>
                  {validationResult.valid && (
                    <div style={{ color: '#4ade80' }}>
                      Structure valid{validationResult.strategy_name ? ` — "${validationResult.strategy_name}"` : ''}
                    </div>
                  )}
                  {validationResult.errors?.map((e, i) => (
                    <div key={i} style={{ color: '#f87171' }}>• {e}</div>
                  ))}
                  {validationResult.warnings?.map((w, i) => (
                    <div key={i} style={{ color: '#fbbf24' }}>⚠ {w}</div>
                  ))}
                  {!validationResult.valid && (
                    <div style={{ color: '#6b7280', marginTop: 4, fontSize: 10 }}>
                      Fix errors above, then validate again before running.
                    </div>
                  )}
                </div>
              )}

              {activeTab === 'yaml' && !validationResult && yamlContent.trim() && (
                <div style={{ color: '#6b7280', fontSize: 10, marginTop: 4 }}>
                  Click VALIDATE YAML before running.
                </div>
              )}
            </>
          )}

          {/* ── Shared: Date Range ────────────────────────── */}
          <div style={S.section}>DATE RANGE</div>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>From</div>
              <input
                type="date"
                style={S.input}
                value={dateFrom}
                onChange={(e) => setDateFrom(e.target.value)}
                disabled={isRunning}
              />
            </div>
            <div style={S.col}>
              <div style={S.label}>To</div>
              <input
                type="date"
                style={S.input}
                value={dateTo}
                onChange={(e) => setDateTo(e.target.value)}
                disabled={isRunning}
              />
            </div>
          </div>
          {dateRangeInverted && (
            <div style={S.banner('danger')}>
              ⚠ "From" must be on or before "To" — swap the dates to enable RUN.
            </div>
          )}

          {/* ── Shared: Parameters ───────────────────────── */}
          <div style={S.section}>PARAMETERS</div>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>Capital (USDT)</div>
              <input
                type="number"
                style={S.input}
                value={capital}
                min="10"
                step="100"
                onChange={(e) => setCapital(e.target.value)}
                disabled={isRunning}
              />
            </div>
            <div style={S.col}>
              <div style={S.label}>Leverage</div>
              <input
                type="number"
                style={S.input}
                value={leverage}
                min="1"
                max="125"
                onChange={(e) => setLeverage(e.target.value)}
                disabled={isRunning}
              />
            </div>
          </div>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>Slippage %</div>
              <input
                type="number"
                style={S.input}
                value={slippagePct}
                min="0"
                step="0.001"
                onChange={(e) => setSlippagePct(e.target.value)}
                disabled={isRunning}
              />
            </div>
            <div style={S.col}>
              <div style={S.label}>Fees %</div>
              <input
                type="number"
                style={S.input}
                value={feesPct}
                min="0"
                step="0.001"
                onChange={(e) => setFeesPct(e.target.value)}
                disabled={isRunning}
              />
            </div>
          </div>

          {/* ── Advanced controls ───────────────────────── */}
          <details style={{ marginTop: 8 }}>
            <summary style={{ ...S.section, cursor: 'pointer', userSelect: 'none' }}>ADVANCED</summary>
            <div style={S.row}>
              <div style={S.col}>
                <div style={S.label}>Execution Mode</div>
                <select style={S.select} value={executionMode} onChange={(e) => {
                  setExecutionMode(e.target.value)
                }} disabled={isRunning}>
                  <option value="nautilus_trade_fill">Replay Nautilus — native fills (default, faithful to paper/real)</option>
                  <option value="compat_fixed_slippage">Replay compat — TradeSimulator (baseline/debug)</option>
                  <option value="nautilus_l2_fill">L2 fills (Phase 5 — not implemented)</option>
                </select>
              </div>
              <div style={S.col}>
                <div style={S.label}>Planner Mode</div>
                <select style={S.select} value={plannerMode} onChange={(e) => setPlannerMode(e.target.value)} disabled={isRunning}>
                  <option value="warn">warn</option>
                  <option value="strict">strict</option>
                  <option value="compat">compat</option>
                </select>
              </div>
            </div>
            <div style={S.row}>
              <div style={S.col}>
                <div style={S.label}>Max Ticks</div>
                <input type="number" style={S.input} value={maxTicks} min="1" placeholder="no limit" onChange={(e) => setMaxTicks(e.target.value)} disabled={isRunning} />
              </div>
              <div style={S.col}>
                <div style={S.label}>Cache Mode</div>
                <select
                  value={cacheMode}
                  onChange={(e) => {
                    setCacheMode(e.target.value)
                    if (e.target.value !== 'nautilus_native') setCacheDir('')
                    else setCacheDir(DEFAULT_NAUTILUS_CACHE_DIR)
                  }}
                  disabled={isRunning}
                  style={S.select}
                >
                  <option value="none">No cache — fresh replay (VALIDATED path)</option>
                  <option value="nautilus_native">Cribado — Nautilus cache (SCREENING only · never trust PnL/WR)</option>
                </select>
              </div>
            </div>
            {cacheMode === 'nautilus_native' && (
              <div style={S.row}>
                <div style={S.col}>
                  <div style={S.label}>Cache Directory</div>
                  <input
                    type="text"
                    value={cacheDir}
                    onChange={(e) => setCacheDir(e.target.value)}
                    disabled={isRunning}
                    placeholder={DEFAULT_NAUTILUS_CACHE_DIR}
                    style={S.input}
                  />
                </div>
              </div>
            )}
            {cacheModeIncompatible && (
              <div style={S.banner('danger')}>
                ⚠ Nautilus-native cache requires execution_mode = compat_fixed_slippage
              </div>
            )}
            <div style={S.banner('info')}>
              ℹ Gate status determines result_class. Parity gates are now automated CI (B1).
              See docs/NAUTILUS_BACKTESTER_USAGE.md.
            </div>
          </details>

          {/* ── Run button ────────────────────────────────── */}
          <button style={S.btnRun(runDisabled)} onClick={handleRun} disabled={runDisabled}>
            {launching ? 'LAUNCHING...' : isRunning ? 'RUNNING...' : 'RUN BACKTEST'}
          </button>

          {activeTab === 'yaml' && !validationResult?.valid && yamlContent.trim() && !isRunning && (
            <div style={{ color: '#6b7280', fontSize: 10, marginTop: 4, textAlign: 'center' }}>
              Validate YAML to enable run
            </div>
          )}

          {isRunning && (
            <button style={S.btnCancel} onClick={handleCancel}>
              CANCEL
            </button>
          )}

          {error && (
            <div style={{ color: '#f87171', fontSize: 11, marginTop: 8, padding: '4px 6px', background: '#450a0a', borderRadius: 4, whiteSpace: 'pre-wrap' }}>
              {error}
            </div>
          )}
        </div>

        {/* ── Right: Status + Results ──────────────────────────────────── */}
        <div>
          {/* Status */}
          {runStatus && (
            <div style={{ marginBottom: 10 }}>
              <div style={S.section}>STATUS</div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                <span style={S.statusBadge(runStatus.status)}>
                  {runStatus.status.toUpperCase()}
                </span>
                <span style={{ color: '#6b7280', fontSize: 10 }}>
                  {runStatus.strategy}{runStatus.yaml_inline ? ' [inline]' : ''} · {runStatus.date_from} → {runStatus.date_to}
                </span>
              </div>

              {/* Progress bar */}
              <div style={S.progressBar()}>
                <div style={S.progressFill(runStatus.progress_pct)} />
              </div>
              <div style={{ color: '#6b7280', fontSize: 10, marginTop: 2 }}>
                {runStatus.progress_pct?.toFixed(0)}%
                {runStatus.elapsed_seconds ? ` · ${runStatus.elapsed_seconds}s elapsed` : ''}
              </div>
              {runStatus.status_message && (
                <div style={{ color: '#9ca3af', fontSize: 10, marginTop: 2 }}>
                  {runStatus.status_message}
                </div>
              )}

              {/* Error message */}
              {isError && runStatus.error_msg && (
                <div style={{ color: '#f87171', fontSize: 10, marginTop: 4, padding: '4px 6px', background: '#450a0a', borderRadius: 4, whiteSpace: 'pre-wrap' }}>
                  {runStatus.error_msg}
                </div>
              )}

              {/* Log tail */}
              {runStatus.log_tail && (
                <div ref={logBoxRef} style={S.logBox}>
                  {runStatus.log_tail}
                </div>
              )}
            </div>
          )}

          {/* Results */}
          {isDone && result && (
            <>
              <div style={S.section}>METRICS</div>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
                <span style={S.tag(resultExecutionMode === 'nautilus_trade_fill' ? 'ok' : resultExecutionMode === 'compat_fixed_slippage' ? 'info' : 'danger')}>
                  {resultExecutionMode}
                </span>
                {resultClass && (
                  <span style={S.tag(
                    resultClass === 'VALIDATED' ? 'ok' :
                    resultClass === 'SCREENING' ? 'warn' :
                    resultClass === 'COMPAT' ? 'warn' :
                    'danger'
                  )}>
                    {resultClass}
                  </span>
                )}
                {validationStatus && (
                  <span
                    style={S.tag(validationStatus === 'VALIDATED' ? 'info' : 'warn')}
                    title="Actor plan completeness (full/dependency plan, no approximated indicators). This is about the indicator PLAN, NOT the result's trust level — see the result_class badge for that."
                  >
                    {`PLAN: ${validationStatus === 'VALIDATED' ? 'COMPLETE' : validationStatus}`}
                  </span>
                )}
                {cacheBadge && <span style={S.tag('info')} title={cacheTooltip}>{cacheBadge}</span>}
              </div>
              {resultClass === 'SCREENING' && (
                <div style={S.banner('warn')}>
                  ⚠ {cacheSource === 'nautilus_native'
                    ? 'Nautilus-native cache screening result — validate candidates with fresh Nautilus replay before claiming edge.'
                    : 'Cache screening result — validate candidates with fresh Nautilus replay before claiming edge.'}
                </div>
              )}
              {resultClass === 'COMPAT' && (
                <div style={S.banner('warn')}>
                  ⚠ Compat result — uses TradeSimulator fills (compat_fixed_slippage), not Nautilus native execution.
                  Run with nautilus_trade_fill to obtain a VALIDATED or EXPERIMENTAL result.
                </div>
              )}
              {resultClass === 'EXPERIMENTAL' && (
                <div style={S.banner('danger')}>
                  ⚠ Experimental result — not fully promoted for edge validation.
                </div>
              )}
              {resultClass === 'BLOCKED' && (
                <div style={S.banner('danger')}>
                  ⚠ Result blocked{failedGates?.length ? ` — failed gates: ${failedGates.join(', ')}` : ''}.
                </div>
              )}
              {gateStatus === 'untested' && (
                <div style={S.banner('warn')}>
                  ⚠ Fidelity gates untested for this result.
                </div>
              )}
              {actorWarning && <div style={S.banner('warn')}>⚠ {actorWarning}</div>}
              <div style={S.metricsGrid}>
                <MetricItem label="PnL Net" value={m.total_pnl} signed decimals={2} suffix=" USDT" />
                <MetricItem label="PnL %" value={m.total_pnl_pct} signed decimals={2} suffix="%" />
                <MetricItem label="Win Rate" value={m.win_rate} decimals={1} suffix="%" />
                <MetricItem label="Profit Factor" value={m.profit_factor} decimals={2} />
                <MetricItem label="Total Trades" value={m.total_trades} decimals={0} />
                <MetricItem label="Max Drawdown" value={m.max_drawdown_pct} signed={false} decimals={1} suffix="%" />
                <MetricItem label="Sharpe" value={m.sharpe_ratio} signed decimals={2} />
                <MetricItem label="Expectancy" value={m.expectancy} signed decimals={2} suffix=" USDT" />
                <MetricItem label="Avg Win" value={m.avg_win} signed decimals={2} suffix=" USDT" />
                <MetricItem label="Avg Loss" value={m.avg_loss} signed decimals={2} suffix=" USDT" />
                <MetricItem label="SQN" value={m.sqn} signed decimals={2} />
                <MetricItem label="Calmar" value={m.calmar_ratio} signed decimals={2} />
              </div>

              {result.equity_curve?.length > 1 && (
                <>
                  <div style={S.section}>EQUITY CURVE</div>
                  <EquityCurveChart equity={result.equity_curve} />
                </>
              )}

              {result.report_text && (
                <>
                  <div style={S.section}>REPORT</div>
                  <div style={{ ...S.logBox, maxHeight: 200, color: 'var(--color-fg-dim)' }}>
                    {result.report_text}
                  </div>
                </>
              )}

              {/* ── Export buttons ──────────────────────────────────── */}
              <div style={{ display: 'flex', gap: 8, marginTop: 12 }}>
                <button style={S.btnSmall('#818cf8')} onClick={handleExportCsv}>
                  CSV Trades
                </button>
                <button style={S.btnSmall('#818cf8')} onClick={handleExportJson}>
                  JSON Metrics
                </button>
              </div>

              {/* ── Trades table ────────────────────────────────────── */}
              <details style={{ marginTop: 12 }}>
                <summary style={{ ...S.section, cursor: 'pointer', userSelect: 'none' }}>
                  TRADES ({result.trades?.length ?? 0})
                </summary>
                {result.trades && result.trades.length > 0 ? (
                  <div style={{ height: 440, marginTop: 6 }}>
                    <TradesDetailTable trades={result.trades} />
                  </div>
                ) : (
                  <div style={{ color: '#6b7280', fontSize: 11, padding: '12px 4px', textAlign: 'center' }}>
                    No trades for this run — the strategy opened no positions in the selected range.
                  </div>
                )}
              </details>

              {/* ── By Exit Reason ──────────────────────────────────── */}
              {m.by_exit_reason && Object.keys(m.by_exit_reason).length > 0 && (
                <details style={{ marginTop: 12 }}>
                  <summary style={{ ...S.section, cursor: 'pointer', userSelect: 'none' }}>
                    BY EXIT REASON
                  </summary>
                  <table style={{ width: '100%', borderCollapse: 'collapse', marginTop: 6, fontSize: 11 }}>
                    <thead>
                      <tr style={{ color: '#9ca3af', textAlign: 'left' }}>
                        <th style={{ padding: '3px 6px', borderBottom: '1px solid #1f2937' }}>Reason</th>
                        <th style={{ padding: '3px 6px', borderBottom: '1px solid #1f2937', textAlign: 'right' }}>Count</th>
                        <th style={{ padding: '3px 6px', borderBottom: '1px solid #1f2937', textAlign: 'right' }}>Win%</th>
                        <th style={{ padding: '3px 6px', borderBottom: '1px solid #1f2937', textAlign: 'right' }}>Total PnL</th>
                        <th style={{ padding: '3px 6px', borderBottom: '1px solid #1f2937', textAlign: 'right' }}>Avg PnL</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(Object.entries(m.by_exit_reason) as [string, any][]).map(([reason, row]) => {
                        const pnlColor = row.total_pnl > 0 ? '#22c55e' : row.total_pnl < 0 ? '#ef4444' : '#f59e0b'
                        const avgColor = row.avg_pnl > 0 ? '#22c55e' : row.avg_pnl < 0 ? '#ef4444' : '#f59e0b'
                        return (
                          <tr key={reason} style={{ borderBottom: '1px solid #111827' }}>
                            <td style={{ padding: '3px 6px', color: '#e5e7eb' }}>{reason}</td>
                            <td style={{ padding: '3px 6px', textAlign: 'right', color: '#e5e7eb' }}>{row.count}</td>
                            <td style={{ padding: '3px 6px', textAlign: 'right', color: '#e5e7eb' }}>{formatNumber(row.win_rate, 1)}%</td>
                            <td style={{ padding: '3px 6px', textAlign: 'right', color: pnlColor }}>{formatPnl(row.total_pnl)}</td>
                            <td style={{ padding: '3px 6px', textAlign: 'right', color: avgColor }}>{formatPnl(row.avg_pnl)}</td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </details>
              )}

              {/* ── By Market Mode ──────────────────────────────────── */}
              {m.by_market_mode && Object.keys(m.by_market_mode).length > 0 && (
                <details style={{ marginTop: 12 }}>
                  <summary style={{ ...S.section, cursor: 'pointer', userSelect: 'none' }}>
                    BY MARKET MODE
                  </summary>
                  {(() => {
                    const entries = Object.entries(m.by_market_mode) as [string, any][]
                    const hasAvgPnl = entries.some(([, row]) => row.avg_pnl !== undefined)
                    return (
                      <table style={{ width: '100%', borderCollapse: 'collapse', marginTop: 6, fontSize: 11 }}>
                        <thead>
                          <tr style={{ color: '#9ca3af', textAlign: 'left' }}>
                            <th style={{ padding: '3px 6px', borderBottom: '1px solid #1f2937' }}>Mode</th>
                            <th style={{ padding: '3px 6px', borderBottom: '1px solid #1f2937', textAlign: 'right' }}>Trades</th>
                            <th style={{ padding: '3px 6px', borderBottom: '1px solid #1f2937', textAlign: 'right' }}>Win%</th>
                            <th style={{ padding: '3px 6px', borderBottom: '1px solid #1f2937', textAlign: 'right' }}>Total PnL</th>
                            {hasAvgPnl && (
                              <th style={{ padding: '3px 6px', borderBottom: '1px solid #1f2937', textAlign: 'right' }}>Avg PnL</th>
                            )}
                          </tr>
                        </thead>
                        <tbody>
                          {entries.map(([mode, row]) => {
                            const pnlColor = row.total_pnl > 0 ? '#22c55e' : row.total_pnl < 0 ? '#ef4444' : '#f59e0b'
                            return (
                              <tr key={mode} style={{ borderBottom: '1px solid #111827' }}>
                                <td style={{ padding: '3px 6px', color: '#e5e7eb' }}>{mode}</td>
                                <td style={{ padding: '3px 6px', textAlign: 'right', color: '#e5e7eb' }}>{row.trades}</td>
                                <td style={{ padding: '3px 6px', textAlign: 'right', color: '#e5e7eb' }}>{formatNumber(row.win_rate, 1)}%</td>
                                <td style={{ padding: '3px 6px', textAlign: 'right', color: pnlColor }}>{formatPnl(row.total_pnl)}</td>
                                {hasAvgPnl && (
                                  <td style={{ padding: '3px 6px', textAlign: 'right', color: row.avg_pnl > 0 ? '#22c55e' : row.avg_pnl < 0 ? '#ef4444' : '#f59e0b' }}>
                                    {formatPnl(row.avg_pnl)}
                                  </td>
                                )}
                              </tr>
                            )
                          })}
                        </tbody>
                      </table>
                    )
                  })()}
                </details>
              )}
            </>
          )}

          {/* No run yet */}
          {!runStatus && !error && (
            <div style={{ color: '#374151', fontSize: 11, marginTop: 20, textAlign: 'center' }}>
              Configure and run a backtest to see results.
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

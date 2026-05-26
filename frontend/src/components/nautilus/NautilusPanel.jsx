/**
 * NautilusPanel — dedicated backtester panel for the Nautilus engine.
 *
 * Layout: 2-column (form left, results right).
 * - Left: strategy selector, date pickers, capital/leverage/fees, RUN button.
 * - Right: status/progress, log tail, metrics table, equity mini-chart.
 *
 * API calls: /api/nautilus/backtest/* (same origin as backend).
 * No state management library — local useState for simplicity.
 */

import { useState, useEffect, useRef, useCallback } from 'react'

// ── Styles ────────────────────────────────────────────────────────────────────

const S = {
  wrap: {
    background: '#111827',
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
  row: { display: 'flex', gap: 8, marginBottom: 8, flexWrap: 'wrap' },
  col: { flex: 1, minWidth: 80 },
  btnRun: (disabled) => ({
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
  statusBadge: (status) => {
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
  progressBar: (pct) => ({
    height: 4,
    borderRadius: 2,
    background: '#1f2937',
    overflow: 'hidden',
    marginTop: 4,
    position: 'relative',
  }),
  progressFill: (pct) => ({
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
  metricValue: (positive) => ({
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

function MetricItem({ label, value, signed = false, decimals = 2, suffix = '' }) {
  const numVal = typeof value === 'number' ? value : parseFloat(value)
  const isPositive = signed ? (numVal > 0 ? true : numVal < 0 ? false : null) : null
  let display = '—'
  if (value !== null && value !== undefined && !isNaN(numVal)) {
    const prefix = signed && numVal > 0 ? '+' : ''
    display = `${prefix}${numVal.toFixed(decimals)}${suffix}`
  }
  return (
    <div style={S.metricItem}>
      <span style={S.metricLabel}>{label}</span>
      <span style={S.metricValue(isPositive)}>{display}</span>
    </div>
  )
}

function EquityCurveChart({ equity }) {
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
  // Form state
  const [strategies, setStrategies] = useState([])
  const [strategy, setStrategy] = useState('')
  const [dateFrom, setDateFrom] = useState('2026-03-10')
  const [dateTo, setDateTo] = useState('2026-03-10')
  const [capital, setCapital] = useState('500')
  const [leverage, setLeverage] = useState('5')
  const [slippagePct, setSlippagePct] = useState('0.01')
  const [feesPct, setFeesPct] = useState('0.055')

  // Run state
  const [runId, setRunId] = useState(null)
  const [runStatus, setRunStatus] = useState(null) // full status dict
  const [result, setResult] = useState(null)
  const [error, setError] = useState(null)
  const [launching, setLaunching] = useState(false)

  const pollTimer = useRef(null)
  const logBoxRef = useRef(null)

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
        const data = await r.json()
        setRunStatus(data)
        if (data.status === 'done') {
          clearInterval(pollTimer.current)
          // Load result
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

  useEffect(() => {
    return () => { if (pollTimer.current) clearInterval(pollTimer.current) }
  }, [])

  const handleRun = async () => {
    setError(null)
    setResult(null)
    setRunStatus(null)
    setRunId(null)
    setLaunching(true)

    try {
      const resp = await fetch(`${API_BASE}/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          strategy,
          date_from: dateFrom,
          date_to: dateTo,
          capital: parseFloat(capital),
          leverage: parseInt(leverage, 10),
          slippage_pct: parseFloat(slippagePct),
          fees_pct: parseFloat(feesPct),
        }),
      })
      const data = await resp.json()
      if (!resp.ok) {
        setError(data.detail || 'Failed to launch run')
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
      await fetch(`${API_BASE}/runs/${runId}`, { method: 'DELETE' })
      setRunStatus((prev) => prev ? { ...prev, status: 'cancelled' } : prev)
      if (pollTimer.current) clearInterval(pollTimer.current)
    } catch (e) {}
  }

  const isRunning = runStatus?.status === 'running' || runStatus?.status === 'queued'
  const isDone = runStatus?.status === 'done'
  const isError = runStatus?.status === 'error'
  const runDisabled = launching || isRunning || !strategy

  const m = result?.metrics || {}

  return (
    <div style={S.wrap}>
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

          <button style={S.btnRun(runDisabled)} onClick={handleRun} disabled={runDisabled}>
            {launching ? 'LAUNCHING...' : isRunning ? 'RUNNING...' : 'RUN BACKTEST'}
          </button>

          {isRunning && (
            <button style={S.btnCancel} onClick={handleCancel}>
              CANCEL
            </button>
          )}

          {error && (
            <div style={{ color: '#f87171', fontSize: 11, marginTop: 8, padding: '4px 6px', background: '#450a0a', borderRadius: 4 }}>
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
                  {runStatus.strategy} · {runStatus.date_from} → {runStatus.date_to}
                </span>
              </div>

              {/* Progress bar */}
              <div style={S.progressBar(runStatus.progress_pct)}>
                <div style={S.progressFill(runStatus.progress_pct)} />
              </div>
              <div style={{ color: '#6b7280', fontSize: 10, marginTop: 2 }}>
                {runStatus.progress_pct?.toFixed(0)}%
                {runStatus.elapsed_seconds ? ` · ${runStatus.elapsed_seconds}s elapsed` : ''}
              </div>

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
                  <div style={{ ...S.logBox, maxHeight: 200, color: '#94a3b8' }}>
                    {result.report_text}
                  </div>
                </>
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

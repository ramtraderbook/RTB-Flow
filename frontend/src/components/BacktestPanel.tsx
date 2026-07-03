import { useState, useEffect, useMemo } from 'react'
import {
  AreaChart, Area, BarChart, Bar,
  XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, ReferenceLine, Cell,
} from 'recharts'
import useBacktestStore from '../hooks/useBacktestStore'
import { formatNumber } from '../utils/format'

const API = '/api'

const S: Record<string, any> = {
  wrap: {
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: '12px 16px',
    fontFamily: 'monospace',
    fontSize: 12,
    color: '#e5e7eb',
  },
  header: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 12,
  },
  title: { fontWeight: 'bold', color: '#f9fafb', fontSize: 13 },
  row: { display: 'flex', gap: 8, marginBottom: 8, flexWrap: 'wrap' },
  label: { color: '#6b7280', marginBottom: 2, fontSize: 11 },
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
  },
  btn: (color, disabled) => ({
    background: disabled ? '#1f2937' : color,
    color: disabled ? '#4b5563' : '#fff',
    border: 'none',
    borderRadius: 4,
    padding: '6px 16px',
    fontFamily: 'monospace',
    fontSize: 12,
    fontWeight: 'bold',
    cursor: disabled ? 'not-allowed' : 'pointer',
  }),
  metric: {
    background: '#0f172a',
    borderRadius: 6,
    padding: '8px 10px',
    textAlign: 'center',
    flex: 1,
    minWidth: 90,
  },
  metricValue: (color) => ({
    color: color || '#e5e7eb',
    fontWeight: 'bold',
    fontSize: 14,
  }),
  metricLabel: { color: '#6b7280', fontSize: 10, marginTop: 2 },
  section: { marginTop: 10, marginBottom: 6, color: '#9ca3af', fontSize: 11, borderBottom: '1px solid #1f2937', paddingBottom: 4 },
  table: { width: '100%', borderCollapse: 'collapse', fontSize: 11 },
  th: { color: '#6b7280', padding: '3px 6px', textAlign: 'left', borderBottom: '1px solid #1f2937' },
  td: (pnl) => ({
    padding: '3px 6px',
    borderBottom: '1px solid #111827',
    color: pnl !== undefined ? (pnl >= 0 ? '#22c55e' : '#ef4444') : '#e5e7eb',
  }),
  error: { background: '#1c1917', border: '1px solid #7f1d1d', borderRadius: 6, padding: '8px 12px', color: '#ef4444', marginTop: 8 },
  info: { background: '#0f2231', border: '1px solid #1e3a5f', borderRadius: 6, padding: '8px 12px', color: '#22d3ee', marginTop: 8, textAlign: 'center' },
  historyItem: {
    background: '#0f172a',
    borderRadius: 4,
    padding: '6px 10px',
    marginBottom: 4,
    cursor: 'pointer',
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
  },
}

const fmt = (v, d = 2) => formatNumber(v, d)
const fmtPnl = (v) => (v == null ? '—' : `${v >= 0 ? '+' : ''}$${formatNumber(v, 2)}`)
const fmtPct = (v) => (v == null ? '—' : `${v >= 0 ? '+' : ''}${formatNumber(v, 1)}%`)
const fmtTs = (ts) => {
  if (!ts) return '—'
  const d = new Date(ts > 1e12 ? ts : ts * 1000)
  return `${d.toLocaleDateString('es-AR', { day: '2-digit', month: '2-digit' })} ${d.toLocaleTimeString('es-AR', { hour: '2-digit', minute: '2-digit' })}`
}

const pnlColor = (v) => (v > 0 ? '#22c55e' : v < 0 ? '#ef4444' : '#6b7280')
const wRate = (wr) => (wr >= 55 ? '#22c55e' : wr >= 45 ? '#f59e0b' : '#ef4444')
const pfColor = (pf) => (pf >= 1.5 ? '#22c55e' : pf >= 1 ? '#f59e0b' : '#ef4444')

export default function BacktestPanel() {
  // ── Backtest store ─────────────────────────────────────────────────────────
  const {
    status,
    progress,
    message,
    result: storeResult,
    error: storeError,
    jobId,
    startBacktest,
    cancelBacktest,
    loadStatus,
  } = useBacktestStore()

  const isRunning = status === 'running'
  const isCompleted = status === 'completed'
  const hasError = status === 'error'

  // Form state (local - no necesita persistir entre navegaciones)
  const [form, setForm] = useState({
    strategy_name: 'all',
    date_from: '2025-01-01',
    date_to: '2025-03-01',
    mode: 'fast',
    initial_capital: 500,
    leverage: 5,
    slippage_pct: 0.01,
    symbol: 'btcusdt',
    sizing_mode: 'convergence',    // 'convergence' | 'fixed_usd'
    fixed_usd_amount: 100,
  })

  // Tab state (local)
  const [tab, setTab] = useState('config') // 'config' | 'results' | 'trades' | 'history' | 'recorder'
  const [history, setHistory] = useState([])
  const [availability, setAvailability] = useState(null)

  // HF Recorder state
  const [hfStatus, setHfStatus] = useState(null)
  const [hfLoading, setHfLoading] = useState(false)

  // Result local para la UI (viene del store o de historial cargado)
  const [result, setResult] = useState(null)

  // Al montar: cargar estado del job y datos
  useEffect(() => {
    loadStatus()
    loadHistory()
    loadHfStatus()
  }, [])

  // Cuando el store reporta completado, mostrar resultados
  useEffect(() => {
    if (isCompleted && storeResult) {
      setResult(storeResult)
      setTab('results')
    }
  }, [isCompleted, storeResult])

  useEffect(() => {
    if (tab === 'history') loadHistory()
    if (tab === 'recorder') loadHfStatus()
  }, [tab])

  const setField = (k, v) => setForm((f) => ({ ...f, [k]: v }))

  // NaN guard: los inputs numéricos (parseFloat/parseInt) dan NaN con el campo
  // vacío o un valor no numérico. No bloqueamos el tipeo (se sigue mostrando el
  // valor tal cual llega), pero el submit se deshabilita mientras algún
  // numérico requerido sea inválido — ver runBacktest/numericFieldsValid.
  const numericFieldsValid =
    !isNaN(form.initial_capital) &&
    !isNaN(form.leverage) &&
    !isNaN(form.slippage_pct) &&
    (form.sizing_mode !== 'fixed_usd' || !isNaN(form.fixed_usd_amount))

  const loadHfStatus = async () => {
    try {
      const res = await fetch(`${API}/recorder/depth-hf/status`)
      if (!res.ok) { setHfStatus(null); return }
      setHfStatus(await res.json())
    } catch { setHfStatus(null) }
  }

  const startHfRecorder = async () => {
    setHfLoading(true)
    try {
      const res = await fetch(`${API}/recorder/depth-hf/start`, { method: 'POST' })
      if (!res.ok) {
        const d = await res.json()
        throw new Error(d.detail || `HTTP ${res.status}`)
      }
      await loadHfStatus()
    } catch (err) {
      alert(`Error: ${err.message}`)
    } finally {
      setHfLoading(false)
    }
  }

  const stopHfRecorder = async () => {
    setHfLoading(true)
    try {
      const res = await fetch(`${API}/recorder/depth-hf/stop`, { method: 'POST' })
      if (!res.ok) {
        const d = await res.json()
        throw new Error(d.detail || `HTTP ${res.status}`)
      }
      await loadHfStatus()
    } catch (err) {
      alert(`Error: ${err.message}`)
    } finally {
      setHfLoading(false)
    }
  }

  const checkAvailability = async () => {
    try {
      const params = new URLSearchParams({
        date_from: form.date_from,
        date_to: form.date_to,
        mode: form.mode,
        symbol: form.symbol,
      })
      const res = await fetch(`${API}/backtest/data-availability?${params}`)
      const data = await res.json()
      setAvailability(data.availability)
    } catch { setAvailability(null) }
  }

  const runBacktest = async () => {
    // Guard: nunca enviar NaN al backend (campo numérico vacío/inválido).
    if (!numericFieldsValid) return
    // Limpiar resultado anterior y usar el store para el tracking
    setResult(null)
    await startBacktest(form)
  }

  const loadHistory = async () => {
    try {
      const res = await fetch(`${API}/backtest/runs?limit=20`)
      if (!res.ok) { setHistory([]); return }
      const data = await res.json()
      setHistory(Array.isArray(data) ? data : [])
    } catch { setHistory([]) }
  }

  const loadRun = async (runId) => {
    try {
      const res = await fetch(`${API}/backtest/runs/${runId}`)
      if (!res.ok) return
      const run = await res.json()
      const tradesRes = await fetch(`${API}/backtest/runs/${runId}/trades`)
      const trades = await tradesRes.json()
      setResult({ metrics: run.metrics || run, trades: Array.isArray(trades) ? trades : [], run_id: runId, strategy_name: run.strategy_name })
      setTab('results')
    } catch { /* ignore */ }
  }

  const m = result?.metrics || {}
  const trades = result?.trades || []

  return (
    <div className="bg-panel" style={S.wrap}>
      {/* Header */}
      <div style={S.header}>
        <span style={S.title}>📊 BACKTESTING</span>
        <div style={{ display: 'flex', gap: 4 }}>
          {['config', 'results', 'trades', 'history', 'recorder'].map((t) => (
            <button
              key={t}
              onClick={() => setTab(t)}
              style={{
                background: tab === t ? (t === 'recorder' ? '#7c3aed' : '#1d4ed8') : '#1f2937',
                color: tab === t ? '#fff' : '#9ca3af',
                border: 'none',
                borderRadius: 4,
                padding: '3px 10px',
                fontFamily: 'monospace',
                fontSize: 11,
                cursor: 'pointer',
              }}
            >
              {t === 'config' ? 'Config'
                : t === 'results' ? 'Resultados'
                : t === 'trades' ? `Trades (${trades.length})`
                : t === 'history' ? 'Historial'
                : hfStatus?.running ? '⏺ Grabando' : '⏺ Recorder'}
            </button>
          ))}
        </div>
      </div>

      {/* CONFIG TAB */}
      {tab === 'config' && (
        <div>
          <div style={S.row}>
            <div style={{ flex: 2, minWidth: 120 }}>
              <div style={S.label}>Estrategia</div>
              <input
                style={S.input}
                value={form.strategy_name}
                onChange={(e) => setField('strategy_name', e.target.value)}
                placeholder='all | momentum_long | ...'
              />
            </div>
            <div style={{ flex: 1, minWidth: 80 }}>
              <div style={S.label}>Modo</div>
              <select style={S.select} value={form.mode} onChange={(e) => setField('mode', e.target.value)}>
                <option value='fast'>fast (klines)</option>
                <option value='precise'>precise (ticks)</option>
                <option
                  value='full'
                  disabled={!hfStatus?.total_days}
                >
                  {hfStatus?.total_days
                    ? `full (ticks + depth) [${hfStatus.date_range?.from || '?'} → ${hfStatus.date_range?.to || '?'}]`
                    : 'full (sin datos de depth)'}
                </option>
              </select>
              {form.mode === 'full' && hfStatus?.date_range && (
                <div style={{ color: '#a78bfa', fontSize: 10, marginTop: 2 }}>
                  Depth disponible: {hfStatus.date_range.from} → {hfStatus.date_range.to} ({hfStatus.total_days} días, {hfStatus.total_size_mb?.toFixed(1)} MB)
                </div>
              )}
              {form.mode === 'full' && hfStatus?.date_range && (
                form.date_from < hfStatus.date_range.from || form.date_to > hfStatus.date_range.to
              ) && (
                <div style={{ color: '#f59e0b', fontSize: 10, marginTop: 2 }}>
                  ⚠ Rango fuera de datos depth disponibles
                </div>
              )}
            </div>
          </div>

          <div style={S.row}>
            <div style={{ flex: 1 }}>
              <div style={S.label}>Fecha inicio</div>
              <input style={S.input} type='date' value={form.date_from} onChange={(e) => setField('date_from', e.target.value)} />
            </div>
            <div style={{ flex: 1 }}>
              <div style={S.label}>Fecha fin</div>
              <input style={S.input} type='date' value={form.date_to} onChange={(e) => setField('date_to', e.target.value)} />
            </div>
          </div>

          <div style={S.row}>
            <div style={{ flex: 1, minWidth: 80 }}>
              <div style={S.label}>Capital (USDT)</div>
              <input style={S.input} type='number' value={form.initial_capital} onChange={(e) => setField('initial_capital', parseFloat(e.target.value))} />
            </div>
            <div style={{ flex: 1, minWidth: 60 }}>
              <div style={S.label}>Leverage</div>
              <input style={S.input} type='number' min={1} max={125} value={form.leverage} onChange={(e) => setField('leverage', parseInt(e.target.value))} />
            </div>
            <div style={{ flex: 1, minWidth: 60 }}>
              <div style={S.label}>Slippage %</div>
              <input style={S.input} type='number' step={0.001} value={form.slippage_pct} onChange={(e) => setField('slippage_pct', parseFloat(e.target.value))} />
            </div>
          </div>

          {/* Position Sizing */}
          <div style={{ marginBottom: 8 }}>
            <div style={{ color: '#9ca3af', fontSize: 11, borderBottom: '1px solid #1f2937', paddingBottom: 3, marginBottom: 6 }}>
              POSITION SIZING
            </div>
            <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
              {[
                { value: 'convergence', label: 'Convergencia (% capital)' },
                { value: 'fixed_usd', label: 'Monto fijo (USD)' },
              ].map((opt) => (
                <label key={opt.value} style={{ display: 'flex', alignItems: 'center', gap: 4, cursor: 'pointer' }}>
                  <input
                    type='radio'
                    name='sizing_mode_bt'
                    style={{ accentColor: '#3b82f6', cursor: 'pointer' }}
                    checked={form.sizing_mode === opt.value}
                    onChange={() => setField('sizing_mode', opt.value)}
                  />
                  <span style={{ color: form.sizing_mode === opt.value ? '#93c5fd' : '#6b7280', fontSize: 11 }}>
                    {opt.label}
                  </span>
                </label>
              ))}
              {form.sizing_mode === 'fixed_usd' && (
                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <span style={{ color: '#6b7280', fontSize: 11 }}>Monto:</span>
                  <input
                    style={{ ...S.input, width: 80 }}
                    type='number'
                    step={10}
                    min={1}
                    value={form.fixed_usd_amount}
                    onChange={(e) => setField('fixed_usd_amount', parseFloat(e.target.value))}
                  />
                  <span style={{ color: '#6b7280', fontSize: 11 }}>USDT</span>
                </div>
              )}
              {form.sizing_mode === 'convergence' && (
                <span style={{ color: '#4b5563', fontSize: 10 }}>
                  El % lo define cada estrategia (base_pct + opcionales)
                </span>
              )}
            </div>
          </div>

          <div style={{ display: 'flex', gap: 8, marginTop: 4 }}>
            <button
              style={S.btn('#1d4ed8', isRunning || !numericFieldsValid)}
              onClick={runBacktest}
              disabled={isRunning || !numericFieldsValid}
              title={!numericFieldsValid ? 'Completá Capital, Leverage y Slippage con valores numéricos válidos' : undefined}
            >
              {isRunning ? '⏳ Ejecutando...' : '▶ Iniciar Backtest'}
            </button>
            {isRunning && (
              <button style={S.btn('#7f1d1d', false)} onClick={cancelBacktest}>
                ■ Cancelar
              </button>
            )}
            <button style={S.btn('#374151', isRunning)} onClick={checkAvailability} disabled={isRunning}>
              🔍 Verificar datos
            </button>
          </div>

          {availability && (
            <div style={{ marginTop: 8, padding: '6px 10px', background: '#0f172a', borderRadius: 6, fontSize: 11 }}>
              <span style={{ color: availability.complete ? '#22c55e' : '#f59e0b' }}>
                {availability.complete ? '✓' : '⚠'} Datos: {availability.available_count}/{availability.total_count} días
              </span>
              {availability.missing_days?.length > 0 && (
                <span style={{ color: '#6b7280', marginLeft: 8 }}>
                  Faltantes: {availability.missing_days.slice(0, 3).join(', ')}{availability.missing_days.length > 3 ? '...' : ''}
                </span>
              )}
            </div>
          )}

          {isRunning && (
            <div style={S.info}>
              <div>⏳ {message || 'Backtest en progreso...'} ({progress || 0}%)</div>
              <div style={{ fontSize: 10, color: '#9ca3af', marginTop: 4 }}>
                Modo {form.mode} · Job ID: {jobId}
              </div>
              {progress < 50 && (
                <div style={{ fontSize: 10, color: '#9ca3af', marginTop: 2 }}>
                  Cargando datos y preparando replay...
                </div>
              )}
              {progress >= 50 && progress < 90 && (
                <div style={{ fontSize: 10, color: '#9ca3af', marginTop: 2 }}>
                  Ejecutando replay tick-by-tick...
                </div>
              )}
              {progress >= 90 && (
                <div style={{ fontSize: 10, color: '#9ca3af', marginTop: 2 }}>
                  Procesando resultados...
                </div>
              )}
            </div>
          )}

          {hasError && storeError && <div style={S.error}>⚠ {storeError}</div>}
        </div>
      )}

      {/* RESULTS TAB */}
      {tab === 'results' && (
        <div>
          {!result ? (
            <div style={{ color: '#6b7280', textAlign: 'center', padding: '20px 0' }}>
              Sin resultados. Ejecuta un backtest primero.
            </div>
          ) : (
            <>
              <div style={{ color: '#9ca3af', fontSize: 11, marginBottom: 8 }}>
                {result.strategy_name} · {result.config?.date_from} → {result.config?.date_to} · {result.config?.mode?.toUpperCase()}
                {result.run_id && <span style={{ color: '#4b5563', marginLeft: 8 }}>ID: {result.run_id}</span>}
              </div>

              {/* KPIs principales */}
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
                <div style={S.metric}>
                  <div style={S.metricValue(pnlColor(m.total_pnl))}>{fmtPnl(m.total_pnl)}</div>
                  <div style={S.metricLabel}>PnL Total</div>
                </div>
                <div style={S.metric}>
                  <div style={S.metricValue(pnlColor(m.total_pnl_pct))}>{fmtPct(m.total_pnl_pct)}</div>
                  <div style={S.metricLabel}>Retorno</div>
                </div>
                <div style={S.metric}>
                  <div style={S.metricValue(wRate(m.win_rate))}>{fmt(m.win_rate, 1)}%</div>
                  <div style={S.metricLabel}>Win Rate</div>
                </div>
                <div style={S.metric}>
                  <div style={S.metricValue(pfColor(m.profit_factor))}>{m.profit_factor === Infinity ? '∞' : fmt(m.profit_factor)}</div>
                  <div style={S.metricLabel}>Profit Factor</div>
                </div>
                <div style={S.metric}>
                  <div style={S.metricValue('#e5e7eb')}>{m.total_trades || 0}</div>
                  <div style={S.metricLabel}>Trades</div>
                </div>
              </div>

              {/* Métricas secundarias */}
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
                <div style={S.metric}>
                  <div style={S.metricValue('#ef4444')}>-{fmt(m.max_drawdown_pct, 1)}%</div>
                  <div style={S.metricLabel}>Max DD</div>
                </div>
                <div style={S.metric}>
                  <div style={S.metricValue(m.sharpe_ratio >= 1 ? '#22c55e' : m.sharpe_ratio >= 0 ? '#f59e0b' : '#ef4444')}>{fmt(m.sharpe_ratio)}</div>
                  <div style={S.metricLabel}>Sharpe</div>
                </div>
                <div style={S.metric}>
                  <div style={S.metricValue('#e5e7eb')}>{fmt(m.sortino_ratio)}</div>
                  <div style={S.metricLabel}>Sortino</div>
                </div>
                <div style={S.metric}>
                  <div style={S.metricValue('#a855f7')}>{fmt(m.sqn)}</div>
                  <div style={S.metricLabel}>SQN</div>
                </div>
                <div style={S.metric}>
                  <div style={S.metricValue('#22d3ee')}>{fmt(m.expectancy)}</div>
                  <div style={S.metricLabel}>Expectancy</div>
                </div>
              </div>

              {/* Win/Loss breakdown */}
              <div style={{ display: 'flex', gap: 8, fontSize: 11, marginBottom: 8 }}>
                <span style={{ color: '#22c55e' }}>✓ {m.winners || 0} wins (avg ${fmt(m.avg_win)})</span>
                <span style={{ color: '#ef4444' }}>✗ {m.losers || 0} losses (avg ${fmt(m.avg_loss)})</span>
                <span style={{ color: '#f59e0b' }}>R:R avg {fmt(m.avg_rr)}</span>
              </div>

              {/* Métricas de racha y estancamiento */}
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
                <div style={S.metric}>
                  <div style={S.metricValue('#ef4444')}>{m.max_consecutive_losses ?? 0}</div>
                  <div style={S.metricLabel}>Pérdidas consec.</div>
                </div>
                <div style={S.metric}>
                  <div style={S.metricValue(pnlColor(m.avg_trade))}>{fmtPnl(m.avg_trade)}</div>
                  <div style={S.metricLabel}>Ganancia prom./op.</div>
                </div>
                <div style={S.metric}>
                  <div style={S.metricValue('#f59e0b')}>{m.max_stagnation_days ?? 0} días</div>
                  <div style={S.metricLabel}>Estancamiento</div>
                </div>
              </div>

              {/* Por razón de salida */}
              {m.by_exit_reason && Object.keys(m.by_exit_reason).length > 0 && (
                <>
                  <div style={S.section}>Por Razón de Salida</div>
                  <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginBottom: 8 }}>
                    {Object.entries(m.by_exit_reason).map(([reason, d]: [string, any]) => (
                      <div key={reason} style={{ ...S.metric, minWidth: 80 }}>
                        <div style={S.metricValue(wRate(d.win_rate))}>{reason}</div>
                        <div style={S.metricLabel}>{d.count} · {fmt(d.win_rate, 0)}% WR · {fmtPnl(d.total_pnl)}</div>
                      </div>
                    ))}
                  </div>
                </>
              )}

              {/* ── GRÁFICAS ── */}
              {trades.length > 0 && <BacktestCharts trades={trades} initialCapital={result.config?.initial_capital || 500} />}

              {result.report_dir && (
                <div style={{ color: '#4b5563', fontSize: 10, marginTop: 6 }}>
                  📁 {result.report_dir}
                </div>
              )}
            </>
          )}
        </div>
      )}

      {/* TRADES TAB */}
      {tab === 'trades' && (
        <div>
          {trades.length === 0 ? (
            <div style={{ color: '#6b7280', textAlign: 'center', padding: '20px 0' }}>Sin trades disponibles.</div>
          ) : (
            <div style={{ maxHeight: 320, overflowY: 'auto' }}>
              <table style={S.table}>
                <thead>
                  <tr>
                    {['#', 'Dir', 'Entrada', 'Salida', 'Precio E', 'Precio S', 'PnL $', 'PnL %', 'Razón'].map((h) => (
                      <th key={h} style={S.th}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {trades.map((t) => (
                    <tr key={t.id}>
                      <td style={S.td()}>{t.id}</td>
                      <td style={{ ...S.td(), color: t.direction === 'LONG' ? '#22c55e' : '#ef4444' }}>{t.direction}</td>
                      <td style={S.td()}>{fmtTs(t.entry_time)}</td>
                      <td style={S.td()}>{fmtTs(t.exit_time)}</td>
                      <td style={S.td()}>${fmt(t.entry_price, 0)}</td>
                      <td style={S.td()}>${fmt(t.exit_price, 0)}</td>
                      <td style={S.td(t.pnl_net)}>{fmtPnl(t.pnl_net)}</td>
                      <td style={S.td(t.pnl_pct)}>{fmtPct(t.pnl_pct)}</td>
                      <td style={{ ...S.td(), color: t.exit_reason === 'TP' ? '#22c55e' : t.exit_reason === 'SL' ? '#ef4444' : '#f59e0b' }}>
                        {t.exit_reason}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* RECORDER TAB */}
      {tab === 'recorder' && (
        <div>
          <div style={{ color: '#9ca3af', fontSize: 11, marginBottom: 10 }}>
            DepthHFRecorder — graba 1 snapshot/s del orderbook en Parquet para backtesting modo <strong style={{ color: '#a78bfa' }}>full</strong>
          </div>

          {/* Estado y controles */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10, padding: '8px 10px', background: '#0f172a', borderRadius: 6 }}>
            <div style={{
              width: 10, height: 10, borderRadius: '50%',
              background: hfStatus?.running ? '#22c55e' : '#4b5563',
              boxShadow: hfStatus?.running ? '0 0 6px #22c55e' : 'none',
            }} />
            <div style={{ flex: 1 }}>
              {hfStatus?.running ? (
                <span style={{ color: '#22c55e', fontWeight: 'bold' }}>
                  GRABANDO
                  {hfStatus.recording_since && (
                    <span style={{ color: '#6b7280', fontWeight: 'normal', marginLeft: 8 }}>
                      desde {hfStatus.recording_since.slice(11, 19)} UTC
                      {hfStatus.current_session_duration_minutes > 0 && (
                        <> ({Math.floor(hfStatus.current_session_duration_minutes / 60)}h {Math.floor(hfStatus.current_session_duration_minutes % 60)}min)</>
                      )}
                    </span>
                  )}
                </span>
              ) : (
                <span style={{ color: '#6b7280' }}>DETENIDO</span>
              )}
            </div>
            <button
              style={S.btn(hfStatus?.running ? '#7f1d1d' : '#14532d', hfLoading)}
              onClick={hfStatus?.running ? stopHfRecorder : startHfRecorder}
              disabled={hfLoading}
            >
              {hfLoading ? '...' : hfStatus?.running ? '⏹ DETENER' : '▶ INICIAR GRABACIÓN'}
            </button>
            <button style={S.btn('#374151', hfLoading)} onClick={loadHfStatus} disabled={hfLoading}>
              🔄
            </button>
          </div>

          {/* Datos acumulados */}
          {hfStatus && (
            <>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
                <div style={S.metric}>
                  <div style={S.metricValue('#a78bfa')}>{hfStatus.total_days || 0}</div>
                  <div style={S.metricLabel}>Días grabados</div>
                </div>
                <div style={S.metric}>
                  <div style={S.metricValue('#e5e7eb')}>
                    {hfStatus.total_snapshots ? (hfStatus.total_snapshots / 1000).toFixed(0) + 'K' : '0'}
                  </div>
                  <div style={S.metricLabel}>Snapshots total</div>
                </div>
                <div style={S.metric}>
                  <div style={S.metricValue('#22d3ee')}>
                    {hfStatus.total_size_mb >= 1024
                      ? `${(hfStatus.total_size_mb / 1024).toFixed(1)} GB`
                      : `${(hfStatus.total_size_mb || 0).toFixed(1)} MB`}
                  </div>
                  <div style={S.metricLabel}>Tamaño total</div>
                </div>
                {hfStatus.running && (
                  <div style={S.metric}>
                    <div style={S.metricValue('#22c55e')}>
                      {hfStatus.current_session_snapshots ? (hfStatus.current_session_snapshots / 1000).toFixed(1) + 'K' : '0'}
                    </div>
                    <div style={S.metricLabel}>Esta sesión</div>
                  </div>
                )}
              </div>

              {hfStatus.date_range && (
                <div style={{ color: '#6b7280', fontSize: 11, marginBottom: 8 }}>
                  Rango: <span style={{ color: '#e5e7eb' }}>{hfStatus.date_range.from} → {hfStatus.date_range.to}</span>
                </div>
              )}

              {/* Lista de archivos */}
              {hfStatus.files?.length > 0 && (
                <div style={{ maxHeight: 180, overflowY: 'auto', fontSize: 10 }}>
                  <div style={S.section}>Archivos Parquet</div>
                  <table style={S.table}>
                    <thead>
                      <tr>
                        <th style={S.th}>Fecha</th>
                        <th style={S.th}>Snapshots</th>
                        <th style={S.th}>Tamaño</th>
                      </tr>
                    </thead>
                    <tbody>
                      {hfStatus.files.map((f) => (
                        <tr key={f.date}>
                          <td style={S.td()}>{f.date}</td>
                          <td style={S.td()}>{(f.snapshots / 1000).toFixed(1)}K</td>
                          <td style={S.td()}>{f.size_mb >= 1024 ? `${(f.size_mb / 1024).toFixed(1)} GB` : `${f.size_mb.toFixed(1)} MB`}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {!hfStatus.total_days && !hfStatus.running && (
                <div style={S.info}>
                  Sin datos acumulados. Inicia la grabación para comenzar a acumular snapshots del orderbook.
                </div>
              )}
            </>
          )}

          {!hfStatus && (
            <div style={{ color: '#6b7280', textAlign: 'center', padding: '16px 0' }}>
              No se pudo obtener el estado del recorder.
            </div>
          )}

          <div style={{ marginTop: 10, padding: '6px 10px', background: '#0f172a', borderRadius: 6, fontSize: 10, color: '#4b5563' }}>
            📌 ~50-80 MB/día · ~1,5-2,5 GB/mes · Para limpiar: CLI <code>python scripts/depth_recorder_cli.py clean --before YYYY-MM-DD</code>
          </div>
        </div>
      )}

      {/* HISTORY TAB */}
      {tab === 'history' && (
        <div>
          {history.length === 0 ? (
            <div style={{ color: '#6b7280', textAlign: 'center', padding: '20px 0' }}>
              Sin historial de backtests.
              <br />
              <button style={{ ...S.btn('#374151', false), marginTop: 8 }} onClick={loadHistory}>
                🔄 Actualizar
              </button>
            </div>
          ) : (
            <>
              <div style={{ marginBottom: 8, display: 'flex', justifyContent: 'flex-end' }}>
                <button style={S.btn('#374151', false)} onClick={loadHistory}>🔄 Actualizar</button>
              </div>
              <div style={{ maxHeight: 320, overflowY: 'auto' }}>
                {history.map((run) => (
                  <div key={run.id} style={S.historyItem} onClick={() => loadRun(run.id)}>
                    <div>
                      <span style={{ color: '#e5e7eb', fontWeight: 'bold' }}>{run.strategy_name}</span>
                      <span style={{ color: '#6b7280', marginLeft: 8 }}>{run.date_from} → {run.date_to}</span>
                      <span style={{ color: '#4b5563', marginLeft: 8, fontSize: 10 }}>{run.mode?.toUpperCase()}</span>
                    </div>
                    <div style={{ textAlign: 'right' }}>
                      <div style={{ color: pnlColor(run.total_pnl) }}>{fmtPnl(run.total_pnl)} ({fmtPct(run.total_pnl_pct)})</div>
                      <div style={{ color: '#6b7280', fontSize: 10 }}>
                        {run.total_trades} trades · WR {fmt(run.win_rate, 1)}% · DD -{fmt(run.max_drawdown_pct, 1)}%
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  )
}

// ── Gráficas de backtest ─────────────────────────────────────────────────────

const CHART_STYLE = {
  wrap: { marginTop: 12 },
  title: { color: '#9ca3af', fontSize: 11, borderBottom: '1px solid #1f2937', paddingBottom: 4, marginBottom: 8 },
  tooltip: { background: '#0f172a', border: '1px solid #374151', borderRadius: 4, fontFamily: 'monospace', fontSize: 11, color: '#e5e7eb' },
}

function ChartTooltip({ active, payload, label, prefix = '', suffix = '' }: { active?: any; payload?: any; label?: any; prefix?: string; suffix?: string }) {
  if (!active || !payload?.length) return null
  return (
    <div style={CHART_STYLE.tooltip}>
      <div style={{ color: '#9ca3af', marginBottom: 2 }}>{label}</div>
      {payload.map((p) => (
        <div key={p.dataKey} style={{ color: p.color }}>
          {p.name}: {prefix}{Number(p.value).toFixed(2)}{suffix}
        </div>
      ))}
    </div>
  )
}

function BacktestCharts({ trades, initialCapital }) {
  // Equity curve + drawdown — eje X = número de trade
  const equityData = useMemo(() => {
    if (!trades.length) return []
    let equity = initialCapital
    let peak = initialCapital
    return trades.map((t, i) => {
      equity += (t.pnl_net || 0)
      if (equity > peak) peak = equity
      const dd = peak > 0 ? ((equity - peak) / peak) * 100 : 0
      return { n: i + 1, equity: +equity.toFixed(2), drawdown: +dd.toFixed(2) }
    })
  }, [trades, initialCapital])

  // PnL por trade
  const pnlData = useMemo(() =>
    trades.map((t, i) => ({
      n: i + 1,
      pnl: +(t.pnl_net || 0).toFixed(2),
    })), [trades])

  if (!equityData.length) return null

  const xInterval = Math.max(1, Math.floor(equityData.length / 10))

  return (
    <div style={CHART_STYLE.wrap}>

      {/* ── 1. Equity Curve ── */}
      <div style={CHART_STYLE.title}>Equity Curve</div>
      <ResponsiveContainer width="100%" height={260}>
        <AreaChart data={equityData} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <defs>
            <linearGradient id="equityGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="5%" stopColor="#22c55e" stopOpacity={0.35} />
              <stop offset="95%" stopColor="#22c55e" stopOpacity={0.02} />
            </linearGradient>
          </defs>
          <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
          <XAxis
            dataKey="n"
            tick={{ fill: '#6b7280', fontSize: 10 }}
            interval={xInterval}
            tickLine={false}
            axisLine={{ stroke: '#1f2937' }}
            label={{ value: 'Trade #', position: 'insideBottomRight', offset: -4, fill: '#4b5563', fontSize: 10 }}
          />
          <YAxis
            tick={{ fill: '#6b7280', fontSize: 10 }}
            tickLine={false}
            axisLine={false}
            tickFormatter={(v) => `$${v}`}
            width={54}
          />
          <Tooltip content={<ChartTooltip prefix="$" />} />
          <ReferenceLine y={initialCapital} stroke="#374151" strokeDasharray="4 2" />
          <Area
            type="monotone"
            dataKey="equity"
            name="Capital"
            stroke="#22c55e"
            strokeWidth={2}
            fill="url(#equityGrad)"
            dot={false}
          />
        </AreaChart>
      </ResponsiveContainer>

      {/* ── 2. Drawdown ── */}
      <div style={{ ...CHART_STYLE.title, marginTop: 14 }}>Drawdown (%)</div>
      <ResponsiveContainer width="100%" height={160}>
        <AreaChart data={equityData} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <defs>
            <linearGradient id="ddGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="5%" stopColor="#ef4444" stopOpacity={0.45} />
              <stop offset="95%" stopColor="#ef4444" stopOpacity={0.02} />
            </linearGradient>
          </defs>
          <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
          <XAxis
            dataKey="n"
            tick={{ fill: '#6b7280', fontSize: 10 }}
            interval={xInterval}
            tickLine={false}
            axisLine={{ stroke: '#1f2937' }}
            label={{ value: 'Trade #', position: 'insideBottomRight', offset: -4, fill: '#4b5563', fontSize: 10 }}
          />
          <YAxis
            tick={{ fill: '#6b7280', fontSize: 10 }}
            tickLine={false}
            axisLine={false}
            tickFormatter={(v) => `${v}%`}
            width={46}
          />
          <Tooltip content={<ChartTooltip suffix="%" />} />
          <ReferenceLine y={0} stroke="#374151" />
          <Area
            type="monotone"
            dataKey="drawdown"
            name="Drawdown"
            stroke="#ef4444"
            strokeWidth={2}
            fill="url(#ddGrad)"
            dot={false}
          />
        </AreaChart>
      </ResponsiveContainer>

      {/* ── 3. PnL por Trade ── */}
      <div style={{ ...CHART_STYLE.title, marginTop: 14 }}>PnL por Trade ($)</div>
      <ResponsiveContainer width="100%" height={180}>
        <BarChart data={pnlData} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" vertical={false} />
          <XAxis
            dataKey="n"
            tick={{ fill: '#6b7280', fontSize: 10 }}
            tickLine={false}
            axisLine={{ stroke: '#1f2937' }}
            interval={xInterval}
            label={{ value: 'Trade #', position: 'insideBottomRight', offset: -4, fill: '#4b5563', fontSize: 10 }}
          />
          <YAxis tick={{ fill: '#6b7280', fontSize: 10 }} tickLine={false} axisLine={false} tickFormatter={(v) => `$${v}`} width={46} />
          <Tooltip content={<ChartTooltip prefix="$" />} />
          <ReferenceLine y={0} stroke="#374151" />
          <Bar dataKey="pnl" name="PnL" radius={[2, 2, 0, 0]} maxBarSize={10}>
            {pnlData.map((entry, i) => (
              <Cell key={i} fill={entry.pnl >= 0 ? '#22c55e' : '#ef4444'} fillOpacity={0.85} />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>

    </div>
  )
}

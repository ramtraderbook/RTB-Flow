/**
 * BacktestRunPicker — selects one COMPLETED Nautilus backtest run.
 *
 * Reuses the existing runs listing endpoint (same one NautilusPanel.tsx polls
 * to rehydrate the active run) — no new backend endpoint (locked non-goal).
 * On selection, fetches the run's trade list via /result.
 *
 * Props:
 *   selectedRunId — currently selected run_id (or null)
 *   onSelect      — (run, trades) => void — called after a run + its trades resolve
 */
import { useEffect, useState, useCallback, useRef, type CSSProperties } from 'react'

const API_BASE = '/api/nautilus/backtest'

export default function BacktestRunPicker({ selectedRunId, onSelect }) {
  const [runs, setRuns] = useState([])
  const [isLoading, setIsLoading] = useState(true)
  const [isFetchingTrades, setIsFetchingTrades] = useState(false)
  const [error, setError] = useState(null)
  // Guarda anti-race: si cambiás de run rápido, un fetch viejo (más lento) no
  // debe pisar los trades del run seleccionado más nuevo.
  const latestReqRef = useRef(null)

  useEffect(() => {
    let active = true
    fetch(`${API_BASE}/runs`)
      .then((r) => (r.ok ? r.json() : []))
      .then((data) => {
        if (!active) return
        const done = Array.isArray(data) ? data.filter((run) => run.status === 'done') : []
        setRuns(done)
        setIsLoading(false)
      })
      .catch(() => {
        if (active) setIsLoading(false)
      })
    return () => { active = false }
  }, [])

  const handleChange = useCallback(async (e) => {
    const runId = e.target.value
    if (!runId) {
      onSelect(null, [])
      return
    }
    const run = runs.find((r) => r.run_id === runId)
    latestReqRef.current = runId
    setIsFetchingTrades(true)
    setError(null)
    try {
      const resp = await fetch(`${API_BASE}/runs/${encodeURIComponent(runId)}/result`)
      // Descartar respuesta stale: llegó una selección más nueva mientras tanto.
      if (latestReqRef.current !== runId) return
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
      const data = await resp.json()
      onSelect(run || { run_id: runId }, Array.isArray(data.trades) ? data.trades : [])
    } catch {
      if (latestReqRef.current !== runId) return
      setError('No se pudieron cargar los trades del run seleccionado')
      onSelect(run || { run_id: runId }, [])
    } finally {
      if (latestReqRef.current === runId) setIsFetchingTrades(false)
    }
  }, [runs, onSelect])

  if (isLoading) {
    return <div style={S.hint}>Cargando runs completados…</div>
  }

  if (runs.length === 0) {
    return <div style={S.empty}>No hay runs de backtest completados disponibles.</div>
  }

  return (
    <div style={S.wrap}>
      <label style={S.label}>BACKTEST RUN</label>
      <select style={S.select} value={selectedRunId || ''} onChange={handleChange}>
        <option value="">— seleccionar run —</option>
        {runs.map((r) => (
          <option key={r.run_id} value={r.run_id}>
            {r.strategy || '—'} · {r.run_id} · {r.date_from} → {r.date_to}
          </option>
        ))}
      </select>
      {isFetchingTrades && <span style={S.hint}>Cargando trades…</span>}
      {error && <span style={S.error}>{error}</span>}
    </div>
  )
}

const S: Record<string, CSSProperties> = {
  wrap: { display: 'flex', flexDirection: 'column', gap: 4, fontFamily: 'monospace', fontSize: 11 },
  label: { color: 'var(--color-text-muted)', fontSize: 10, letterSpacing: '0.08em' },
  select: {
    background: 'var(--color-panel-alt)',
    border: '1px solid var(--color-border)',
    borderRadius: 4,
    color: 'var(--color-text)',
    fontFamily: 'monospace',
    fontSize: 12,
    padding: '5px 8px',
  },
  hint: { color: 'var(--color-text-muted)', fontSize: 11, fontFamily: 'monospace' },
  empty: { color: 'var(--color-text-muted)', fontSize: 11, fontFamily: 'monospace', padding: '8px 0' },
  error: { color: '#f43f5e', fontSize: 11, fontFamily: 'monospace' },
}

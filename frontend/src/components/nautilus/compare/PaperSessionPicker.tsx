/**
 * PaperSessionPicker — selects one Nautilus paper session, RUNNING or
 * stopped/offline (offline sessions now persist their full trade_history on
 * graceful shutdown — see scripts/run_live_nautilus.py _PublisherThread).
 *
 * Reuses useNautilusSessions() (list of running + offline sessions) and
 * useNautilusSessionState(sessionId) (per-session snapshot, trade_history).
 * No new backend endpoint — /sessions/{id}/state already serves offline
 * snapshots as-is.
 *
 * Props:
 *   selectedSessionId — currently selected session_id (or null)
 *   onSelectId        — (sessionId) => void — called immediately on user selection
 *   onTradesChange     — (session, trades) => void — called whenever the resolved
 *                         session summary or its trade_history changes
 */
import { useEffect, useMemo, type CSSProperties } from 'react'
import useNautilusSessions from '../../../hooks/useNautilusSessions'
import useNautilusSessionState from '../../../hooks/useNautilusSessionState'

// Extrae el inicio de la sesión del session_id ({strategy}_{YYYYMMDD}_{HHMMSS}).
// Devuelve '' si no matchea la convención (nunca rompe).
function fmtSessionStart(sessionId) {
  const m = /_(\d{8})_(\d{6})$/.exec(sessionId || '')
  if (!m) return ''
  const [, d, t] = m
  return `${d.slice(4, 6)}-${d.slice(6, 8)} ${t.slice(0, 2)}:${t.slice(2, 4)}`
}

export default function PaperSessionPicker({ selectedSessionId, onSelectId, onTradesChange }) {
  const { sessions, isLoading } = useNautilusSessions()
  const selectable = useMemo(
    () => sessions.filter(
      (s) => s.status === 'running' || s.status === 'offline' || s.status === 'unconfirmed_flat',
    ),
    [sessions],
  )
  // keepOffline: true — a STOPPED session's persisted trade_history must still
  // be readable here (comparator needs it); the live panel keeps the default
  // (offline -> null placeholder) behaviour. See JD R3 FIX 1.
  const { state } = useNautilusSessionState(selectedSessionId || null, { keepOffline: true })

  const selectedSummary = useMemo(
    () => selectable.find((s) => s.session_id === selectedSessionId) || null,
    [selectable, selectedSessionId],
  )

  // Propagate trade_history whenever the polled state changes for the selected session.
  useEffect(() => {
    if (!selectedSessionId) {
      onTradesChange(null, [])
      return
    }
    const trades = state && Array.isArray(state.trade_history) ? state.trade_history : []
    onTradesChange(selectedSummary || { session_id: selectedSessionId }, trades)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedSessionId, state, selectedSummary])

  const handleChange = (e) => {
    onSelectId(e.target.value || null)
  }

  if (isLoading) {
    return <div style={S.hint}>Cargando sesiones paper…</div>
  }

  if (selectable.length === 0) {
    return <div style={S.empty}>No hay sesiones paper (en ejecución o detenidas).</div>
  }

  return (
    <div style={S.wrap}>
      <label style={S.label}>SESIÓN PAPER</label>
      <select style={S.select} value={selectedSessionId || ''} onChange={handleChange}>
        <option value="">— seleccionar sesión —</option>
        {selectable.map((s) => {
          const start = fmtSessionStart(s.session_id)
          const indicator = s.status === 'running' ? '●' : '○'
          const label = s.status === 'running' ? 'inicio' : 'detenida'
          return (
            <option key={s.session_id} value={s.session_id}>
              {indicator} {s.strategy || s.session_id}{start ? ` · ${label} ${start}` : ''}
            </option>
          )
        })}
      </select>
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
}

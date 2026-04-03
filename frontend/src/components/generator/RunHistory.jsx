import { useState, useEffect } from 'react'
import { useGeneratorStore } from '../../hooks/useGenerator'

const S = {
  wrap: {
    background: '#111827',
    border: '1px solid #1f2937',
    borderRadius: 8,
    fontFamily: 'monospace',
    fontSize: 12,
    color: '#e5e7eb',
    overflow: 'hidden',
  },
  headerBtn: {
    width: '100%',
    background: 'transparent',
    border: 'none',
    padding: '10px 14px',
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    cursor: 'pointer',
    color: '#9ca3af',
    fontFamily: 'monospace',
    fontSize: 12,
  },
  title: { fontWeight: 'bold', color: '#f9fafb', fontSize: 12 },
  body: { padding: '0 14px 12px 14px' },
  item: (selected) => ({
    background: selected ? '#1e3a5f' : '#0f172a',
    border: `1px solid ${selected ? '#3b82f6' : '#1f2937'}`,
    borderRadius: 4,
    padding: '7px 10px',
    marginBottom: 4,
    cursor: 'pointer',
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'flex-start',
    transition: 'background 0.1s',
  }),
  itemLeft: { flex: 1, minWidth: 0 },
  runId: (selected) => ({
    color: selected ? '#93c5fd' : '#e5e7eb',
    fontWeight: selected ? 'bold' : 'normal',
    fontSize: 11,
    marginBottom: 2,
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap',
  }),
  meta: { color: '#6b7280', fontSize: 10 },
  statusDot: (status) => ({
    width: 6,
    height: 6,
    borderRadius: '50%',
    background: STATUS_COLOR[status] || '#6b7280',
    display: 'inline-block',
    marginRight: 4,
  }),
  delBtn: {
    background: 'transparent',
    border: '1px solid #374151',
    borderRadius: 3,
    color: '#6b7280',
    padding: '2px 6px',
    fontFamily: 'monospace',
    fontSize: 10,
    cursor: 'pointer',
    flexShrink: 0,
    marginLeft: 8,
  },
  confirmBtn: {
    background: 'transparent',
    border: '1px solid #ef4444',
    borderRadius: 3,
    color: '#f87171',
    padding: '2px 6px',
    fontFamily: 'monospace',
    fontSize: 10,
    cursor: 'pointer',
    flexShrink: 0,
    marginLeft: 8,
  },
  emptyMsg: { color: '#4b5563', fontSize: 11, padding: '12px 0', textAlign: 'center' },
}

const STATUS_COLOR = {
  completed: '#22c55e',
  stopped: '#f59e0b',
  error: '#ef4444',
  generating: '#3b82f6',
  backtesting: '#a78bfa',
}

function fmtDate(iso) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    return d.toLocaleDateString('es-ES', { day: '2-digit', month: '2-digit', year: '2-digit' }) +
      ' ' + d.toLocaleTimeString('es-ES', { hour: '2-digit', minute: '2-digit' })
  } catch { return iso }
}

function fmtElapsed(seconds) {
  if (!seconds) return '—'
  const m = Math.floor(seconds / 60)
  const s = Math.round(seconds % 60)
  return m > 0 ? `${m}m ${s}s` : `${s}s`
}

export default function RunHistory() {
  const { runHistory, selectedRunId, loadHistory, loadRun, deleteRun } = useGeneratorStore()
  const [open, setOpen] = useState(false)
  const [confirmDeleteId, setConfirmDeleteId] = useState(null)

  useEffect(() => {
    loadHistory()
  }, [])

  const handleLoad = (runId) => {
    loadRun(runId)
  }

  const handleDelete = (e, runId) => {
    e.stopPropagation()
    if (confirmDeleteId === runId) {
      deleteRun(runId)
      setConfirmDeleteId(null)
    } else {
      setConfirmDeleteId(runId)
      setTimeout(() => setConfirmDeleteId((id) => id === runId ? null : id), 3000)
    }
  }

  return (
    <div style={S.wrap}>
      <button style={S.headerBtn} onClick={() => setOpen((v) => !v)}>
        <div style={S.title}>
          Historial de Runs
          {runHistory.length > 0 && (
            <span style={{ color: '#4b5563', fontWeight: 'normal', marginLeft: 6 }}>
              ({runHistory.length})
            </span>
          )}
        </div>
        <span style={{ fontSize: 10 }}>{open ? '▲' : '▼'}</span>
      </button>

      {open && (
        <div style={S.body}>
          {runHistory.length === 0 ? (
            <div style={S.emptyMsg}>Sin runs registrados aun</div>
          ) : (
            runHistory.map((run) => {
              const isSelected = run.run_id === selectedRunId
              return (
                <div
                  key={run.run_id}
                  style={S.item(isSelected)}
                  onClick={() => handleLoad(run.run_id)}
                >
                  <div style={S.itemLeft}>
                    <div style={S.runId(isSelected)}>
                      <span style={S.statusDot(run.status)} />
                      {run.run_id}
                    </div>
                    <div style={S.meta}>
                      {fmtDate(run.created_at)} &nbsp;|&nbsp;
                      Modo: {run.mode?.toUpperCase()} &nbsp;|&nbsp;
                      {run.total_passed ?? 0}/{run.total_tested ?? 0} pasaron &nbsp;|&nbsp;
                      {fmtElapsed(run.elapsed_seconds)}
                    </div>
                  </div>
                  <button
                    style={confirmDeleteId === run.run_id ? S.confirmBtn : S.delBtn}
                    onClick={(e) => handleDelete(e, run.run_id)}
                    title={confirmDeleteId === run.run_id ? 'Confirmar eliminacion' : 'Eliminar run'}
                  >
                    {confirmDeleteId === run.run_id ? 'Confirmar' : 'x'}
                  </button>
                </div>
              )
            })
          )}
          <div style={{ textAlign: 'right', marginTop: 4 }}>
            <button
              style={{ ...S.delBtn, color: '#93c5fd', borderColor: '#1e3a5f' }}
              onClick={() => loadHistory()}
            >
              Recargar
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

import { useState, useEffect } from 'react'
import { useGeneratorStore } from '../../hooks/useGenerator'

const S: Record<string, any> = {
  wrap: {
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
  tabs: {
    display: 'flex',
    gap: 4,
    marginBottom: 8,
  },
  tab: (active) => ({
    background: active ? '#1e293b' : 'transparent',
    color: active ? '#f9fafb' : '#6b7280',
    border: '1px solid',
    borderColor: active ? '#3b82f6' : '#374151',
    borderRadius: 4,
    padding: '4px 10px',
    fontSize: 11,
    fontFamily: 'monospace',
    cursor: 'pointer',
    transition: 'all 0.15s',
  }),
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
  typeBadge: (meta) => ({
    display: 'inline-block',
    fontSize: 9,
    padding: '1px 5px',
    borderRadius: 3,
    background: meta.bg,
    color: meta.color,
    marginRight: 4,
    fontWeight: 'bold',
    letterSpacing: '0.03em',
    verticalAlign: 'middle',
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

const STATUS_COLOR: Record<string, any> = {
  completed: '#22c55e',
  stopped: '#f59e0b',
  error: '#ef4444',
  generating: '#3b82f6',
  backtesting: '#a78bfa',
}

const TYPE_BADGE_META: Record<string, any> = {
  llm:     { bg: '#2d1f4a', color: '#a78bfa', label: 'LLM' },
  manual:  { bg: '#0a2a30', color: '#22d3ee', label: 'MANUAL' },
  auto:    { bg: '#1e3a5f', color: '#60a5fa', label: 'AUTO' },
}

function getTypeMeta(runId: any) {
  if (runId?.startsWith('llm_')) return TYPE_BADGE_META.llm
  if (runId?.startsWith('gen_manual_')) return TYPE_BADGE_META.manual
  return TYPE_BADGE_META.auto
}

function fmtDate(iso: any) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    return d.toLocaleDateString('es-AR', { day: '2-digit', month: '2-digit', year: '2-digit' }) +
      ' ' + d.toLocaleTimeString('es-AR', { hour: '2-digit', minute: '2-digit' })
  } catch { return iso }
}

function fmtElapsed(seconds: any) {
  if (!seconds) return '—'
  const m = Math.floor(seconds / 60)
  const s = Math.round(seconds % 60)
  return m > 0 ? `${m}m ${s}s` : `${s}s`
}

export default function RunHistory() {
  const { runHistory, llmHistory, selectedRunId, loadHistory, loadRun, deleteRun, selectLLMRun } = useGeneratorStore()
  const [open, setOpen] = useState(false)
  const [histTab, setHistTab] = useState('all')
  const [confirmDeleteId, setConfirmDeleteId] = useState(null)

  useEffect(() => {
    loadHistory()
  }, [loadHistory])

  const rows = histTab === 'llm' ? (llmHistory || []) : (runHistory || [])

  const handleLoad = (run) => {
    if (run.run_id?.startsWith('llm_')) {
      selectLLMRun(run.run_id)
    } else {
      loadRun(run.run_id)
    }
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
    <div className="bg-panel" style={S.wrap}>
      <button style={S.headerBtn} onClick={() => setOpen((v) => !v)}>
        <div style={S.title}>
          Historial de Runs
          {rows.length > 0 && (
            <span style={{ color: '#4b5563', fontWeight: 'normal', marginLeft: 6 }}>
              ({rows.length})
            </span>
          )}
        </div>
        <span style={{ fontSize: 10 }}>{open ? '▲' : '▼'}</span>
      </button>

      {open && (
        <div style={S.body}>
          {/* Tabs */}
          <div style={S.tabs}>
            <button
              style={S.tab(histTab === 'all')}
              onClick={() => setHistTab('all')}
            >
              Todos
            </button>
            <button
              style={S.tab(histTab === 'llm')}
              onClick={() => setHistTab('llm')}
            >
              LLM
            </button>
          </div>

          {rows.length === 0 ? (
            <div style={S.emptyMsg}>
              {histTab === 'llm' ? 'Sin runs LLM registrados' : 'Sin runs registrados aun'}
            </div>
          ) : (
            rows.map((run) => {
              const isSelected = run.run_id === selectedRunId
              const typeMeta = getTypeMeta(run.run_id)
              const isLLM = run.run_id?.startsWith('llm_')
              return (
                <div
                  key={run.run_id}
                  style={S.item(isSelected)}
                  onClick={() => handleLoad(run)}
                >
                  <div style={S.itemLeft}>
                    <div style={S.runId(isSelected)}>
                      <span style={S.statusDot(run.status)} />
                      <span style={S.typeBadge(typeMeta)}>{typeMeta.label}</span>
                      {run.run_id}
                    </div>
                    <div style={S.meta}>
                      {fmtDate(run.created_at)} &nbsp;|&nbsp;
                      {isLLM
                        ? `${run.iters_passed ?? 0}/${run.iters_total ?? 0} candidatas de Cribado`
                        : `Modo: ${run.mode?.toUpperCase()} | ${run.total_passed ?? 0}/${run.total_tested ?? 0} pasaron`
                      } &nbsp;|&nbsp;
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
              onClick={() => histTab === 'llm' ? useGeneratorStore.getState().loadLLMHistory() : loadHistory()}
            >
              Recargar
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

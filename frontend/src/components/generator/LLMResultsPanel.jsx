import { useEffect, useState } from 'react'
import { useGeneratorStore } from '../../hooks/useGenerator'
import LLMSummaryBar from './LLMSummaryBar'
import LLMTopPanel from './LLMTopPanel'
import LLMIterationsTable from './LLMIterationsTable'
import LLMReasoningPanel from './LLMReasoningPanel'

// ── Estilos ────────────────────────────────────────────────────────────────────

const S = {
  empty: {
    background: '#111827',
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: '32px 16px',
    textAlign: 'center',
    color: '#4b5563',
    fontSize: 12,
    fontFamily: 'monospace',
  },
  filterRow: {
    display: 'flex',
    justifyContent: 'flex-end',
    alignItems: 'center',
    gap: 8,
  },
  checkboxLabel: {
    color: '#6b7280',
    fontSize: 11,
    fontFamily: 'monospace',
    cursor: 'pointer',
    display: 'flex',
    alignItems: 'center',
    gap: 4,
  },
}

const API = '/api/generator'

// ── Component ──────────────────────────────────────────────────────────────────

export default function LLMResultsPanel() {
  const { runId, llmIterations, llmTopResults, loadLLMIterations, loadLLMTop } = useGeneratorStore()
  const status = useGeneratorStore((s) => s.status)
  const [runStatus, setRunStatus] = useState(null)
  const [onlyPassed, setOnlyPassed] = useState(false)
  const [displayIterations, setDisplayIterations] = useState([])
  const [selectedIteration, setSelectedIteration] = useState(null)

  // Fetch run status + iterations + top on mount or runId change
  useEffect(() => {
    if (!runId) return
    loadLLMIterations(runId)
    loadLLMTop(runId, 5)
    fetchRunStatus()
  }, [runId])

  // Polling when generating/backtesting
  useEffect(() => {
    if (!runId) return
    if (status !== 'generating' && status !== 'backtesting') return
    const interval = setInterval(() => {
      fetchRunStatus()
      loadLLMIterations(runId)
      loadLLMTop(runId, 5)
    }, 4000)
    return () => clearInterval(interval)
  }, [runId, status])

  // When onlyPassed changes, refetch filtered iterations
  useEffect(() => {
    if (!runId) return
    fetchIterations()
  }, [onlyPassed, runId])

  // Sync displayIterations from store when not filtering
  useEffect(() => {
    if (!onlyPassed) {
      setDisplayIterations(llmIterations)
    }
  }, [llmIterations, onlyPassed])

  async function fetchRunStatus() {
    if (!runId) return
    try {
      const res = await fetch(`${API}/llm/runs/${runId}/status`)
      if (res.ok) {
        const data = await res.json()
        setRunStatus(data)
      }
    } catch (err) {
      console.error('[LLMResultsPanel] Error fetching status:', err)
    }
  }

  async function fetchIterations() {
    if (!runId) return
    try {
      const res = await fetch(`${API}/llm/runs/${runId}/iterations?only_passed=${onlyPassed}`)
      if (res.ok) {
        const data = await res.json()
        setDisplayIterations(data)
      }
    } catch (err) {
      console.error('[LLMResultsPanel] Error fetching iterations:', err)
    }
  }

  function handleSelectIteration(iter) {
    setSelectedIteration((prev) => (prev?.id === iter.id ? null : iter))
  }

  // ── No run active ──────────────────────────────────────────────────────────

  if (!runId) {
    return (
      <div style={S.empty}>
        Configura un run LLM y presiona "Iniciar LLM" para empezar.
      </div>
    )
  }

  // ── Render ────────────────────────────────────────────────────────────────

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <LLMSummaryBar runStatus={runStatus} iterations={llmIterations} />
      <LLMTopPanel topResults={llmTopResults} onSelectIteration={handleSelectIteration} />

      {selectedIteration && (
        <LLMReasoningPanel iteration={selectedIteration} />
      )}

      <div style={S.filterRow}>
        <label style={S.checkboxLabel}>
          <input
            type="checkbox"
            style={{ accentColor: '#6b7280', cursor: 'pointer' }}
            checked={onlyPassed}
            onChange={(e) => setOnlyPassed(e.target.checked)}
          />
          Solo aprobadas
        </label>
      </div>

      <LLMIterationsTable iterations={displayIterations} />
    </div>
  )
}
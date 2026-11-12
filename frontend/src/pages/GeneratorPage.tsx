import { useEffect } from 'react'
import ConfigPanel from '../components/generator/ConfigPanel'
import ProgressPanel from '../components/generator/ProgressPanel'
import ResultsTable from '../components/generator/ResultsTable'
import LLMResultsPanel from '../components/generator/LLMResultsPanel'
import MilestoneFunnel from '../components/generator/MilestoneFunnel'
import RunHistory from '../components/generator/RunHistory'
import { useGeneratorStore } from '../hooks/useGenerator'

// ── Toast ─────────────────────────────────────────────────────────────────────

function Toast({ toast }) {
  if (!toast) return null
  const isOk = toast.type === 'success'
  const isInfo = toast.type === 'info'
  return (
    <div
      style={{
        position: 'fixed',
        bottom: 48,
        right: 16,
        zIndex: 999,
        background: isOk ? '#052e16' : isInfo ? '#0f2231' : '#450a0a',
        border: `1px solid ${isOk ? '#22c55e' : isInfo ? '#3b82f6' : '#ef4444'}`,
        borderRadius: 6,
        padding: '8px 16px',
        color: isOk ? '#4ade80' : isInfo ? '#93c5fd' : '#fca5a5',
        fontFamily: 'monospace',
        fontSize: 12,
        maxWidth: 380,
        boxShadow: '0 4px 16px rgba(0,0,0,0.5)',
        animation: 'fadeIn 0.2s ease',
      }}
    >
      {toast.msg}
    </div>
  )
}

// ── Page ──────────────────────────────────────────────────────────────────────

export default function GeneratorPage() {
  const toast = useGeneratorStore((s) => s.toast)
  const loadStatus = useGeneratorStore((s) => s.loadStatus)
  const loadHistory = useGeneratorStore((s) => s.loadHistory)
  const loadLLMHistory = useGeneratorStore((s) => s.loadLLMHistory)
  const loadLLMIterations = useGeneratorStore((s) => s.loadLLMIterations)
  const loadLLMTop = useGeneratorStore((s) => s.loadLLMTop)
  const runType = useGeneratorStore((s) => s.runType)
  const runId = useGeneratorStore((s) => s.runId)

  // Al montar: recuperar estado del run activo (si hubo reload) + cargar historial
  useEffect(() => {
    loadStatus()
    loadHistory()
    loadLLMHistory()
  }, [loadStatus, loadHistory, loadLLMHistory])

  // Tras rehydration: si hay un run LLM activo, cargar iteraciones/top
  // Se ejecuta cuando loadStatus() termina y el store tiene runId + runType='llm'
  useEffect(() => {
    if (runType === 'llm' && runId) {
      loadLLMIterations(runId)
      loadLLMTop(runId, 5)
    }
  }, [runId, runType, loadLLMIterations, loadLLMTop])

  return (
    <div
      style={{
        height: '100%',
        overflowY: 'auto',
        padding: '8px',
      }}
    >
      {/* Layout 2 columnas en desktop */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'minmax(320px, 40%) 1fr',
          gap: 8,
          alignItems: 'start',
        }}
      >
        {/* ── Columna izquierda: Config ─────────────────────────────── */}
        <div>
          <ConfigPanel />
        </div>

        {/* ── Columna derecha: Progress + Results + History ───────────── */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <ProgressPanel />
          {runType === 'milestone' && <MilestoneFunnel />}
          {runType === 'llm' ? <LLMResultsPanel /> : <ResultsTable />}
          <RunHistory />
        </div>
      </div>

      {/* Toast global */}
      <Toast toast={toast} />
    </div>
  )
}

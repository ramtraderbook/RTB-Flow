import { useEffect, useState } from 'react'
import GeneratorShell, { useGeneratorTab } from '../components/generator/GeneratorShell'
import '../styles/generator-theme.css'
import HelpPopover from '../components/generator/HelpPopover'
import ConfigPanel from '../components/generator/ConfigPanel'
import ProgressPanel from '../components/generator/ProgressPanel'
import ResultsTable from '../components/generator/ResultsTable'
import AutoResults from '../components/generator/results/AutoResults'
import LLMResultsPanel from '../components/generator/LLMResultsPanel'
import RunHistory from '../components/generator/RunHistory'
import NicheArchive from '../components/generator/NicheArchive'
import { CompareRuns } from '../components/generator/LLMQualityPanel'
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
  const selectedRunId = useGeneratorStore((s) => s.selectedRunId)
  const status = useGeneratorStore((s) => s.status)
  const [mode, setMode] = useState<'auto' | 'llm'>('llm')
  const { tab, setTab } = useGeneratorTab(['started', 'generating', 'backtesting', 'paused'].includes(status))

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

  // En vivo y Resultados muestran el tipo del run cargado; Lanzar conserva el modo del formulario.
  const hasQualityRun = Boolean(runId && selectedRunId === runId && (runType === 'llm' || runType === 'milestone'))
  const displayedMode = runId && (tab === 'live' || tab === 'results')
    ? (runType === 'llm' || runType === 'milestone' ? 'llm' : 'auto')
    : mode

  return (
    <div className="gen-theme gen-shell-wrapper">
      <GeneratorShell mode={displayedMode} onModeChange={(next) => { setMode(next); setTab('launch') }} tab={tab} onTabChange={setTab} />
      <div role="tabpanel" id="gen-panel" aria-labelledby={`gen-tab-${tab}`}>
        <div hidden={tab !== 'launch'}><ConfigPanel mode={mode} onModeChange={setMode} /></div>
        <div hidden={tab !== 'live'}>{runType !== 'llm' && runType !== 'milestone' && <ProgressPanel />}</div>
        {tab === 'quality' && hasQualityRun && <section className="gen-quality-intro"><h2>Calidad de búsqueda <HelpPopover label="Ayuda: Calidad de búsqueda">Corrida seleccionada: {runId} · evidencia descriptiva, no financiera.</HelpPopover></h2><p>Corrida: {runId} · evidencia no financiera.</p></section>}
        {tab === 'quality' && hasQualityRun && runType === 'milestone' && <section className="llm-quality-notice"><h3>Carril milestone <HelpPopover label="Ayuda: Carril milestone">Las métricas de calidad por iteración se calculan solo para el carril clásico</HelpPopover></h3><p>Métricas por iteración: solo carril clásico</p></section>}
        <div className={tab === 'quality' ? 'llm-page-quality-board' : undefined} hidden={tab !== 'live' && tab !== 'results' && !(tab === 'quality' && hasQualityRun)}>{(runType === 'llm' || runType === 'milestone') && <div hidden={tab === 'quality' && runType === 'milestone'}><LLMResultsPanel milestoneFunnel hideQualityArchive section={tab === 'live' || tab === 'results' || tab === 'quality' ? tab : 'live'} /></div>}{tab === 'quality' && hasQualityRun && <NicheArchive runId={runId!} />}{tab === 'quality' && hasQualityRun && runType === 'milestone' && <section className="gen-quality-card"><CompareRuns runId={runId!} url={`/api/generator/llm/runs/${encodeURIComponent(runId!)}/quality`} /></section>}</div>
        <div hidden={tab !== 'results'}>{runType === 'auto' ? <AutoResults /> : runType !== 'llm' && runType !== 'milestone' && <ResultsTable />}</div>
        <div hidden={tab !== 'history'}><RunHistory embedded onViewQuality={() => setTab('quality')} /></div>
        {tab === 'quality' && !hasQualityRun && <div className="gen-results-empty"><p>Elegí una corrida LLM en Historial para ver su calidad</p><button type="button" className="gen-history-action" onClick={() => setTab('history')}>Ir a Historial</button></div>}
      </div>
      <Toast toast={toast} />
    </div>
  )
}

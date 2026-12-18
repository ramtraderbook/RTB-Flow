import { useState, useEffect, useRef } from 'react'
import HelpPopover from './HelpPopover'
import { makerExecutionLabel } from './launch/ExecutionSection'
import { fetchCapabilities } from '../../utils/runCapabilities'
import { projectMilestoneResults, useGeneratorStore } from '../../hooks/useGenerator'

import { milestoneReasonLabel, resolveRunStatus } from './runStatus'
import './RunHistory.css'

const TYPE_BADGE_META: Record<string, any> = {
  llm: { label: 'LLM' }, manual: { label: 'MANUAL' }, auto: { label: 'AUTO' }, unknown: { label: 'TIPO DESCONOCIDO' },
}

function getTypeMeta(run: any) {
  if (run.run_type === 'llm') return TYPE_BADGE_META.llm
  if (run.run_type === 'auto' || run.mode === 'auto' || run.launch_mode === 'auto') return TYPE_BADGE_META.auto
  if (run.run_type === 'manual' || run.mode === 'manual' || run.launch_mode === 'manual') return TYPE_BADGE_META.manual
  return TYPE_BADGE_META.unknown
}

function fmtDate(iso: any) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    if (Number.isNaN(d.getTime())) return '—'
    return d.toISOString().slice(0, 16).replace('T', ' ') + ' UTC'
  } catch { return iso }
}

function fmtElapsed(seconds: any) {
  if (!seconds) return '—'
  const m = Math.floor(seconds / 60)
  const s = Math.round(seconds % 60)
  return m > 0 ? `${m}m ${s}s` : `${s}s`
}

function StageCounts({ run }: { run: any }) {
  const llm = run.run_type === 'llm' || run.run_type === 'milestone'
  const valid = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0
  // candidates_count includes all persisted candidate rows, not saved strategies.
  const stages = llm
    ? [run.iterations_completed ?? run.iters_total, run.iters_passed, null, run.validated_count]
    : [run.total_tested, run.total_passed, null, null]
  const maximum = llm ? (run.max_iterations ?? stages[0]) : (run.total_generated ?? stages[0])
  const scale = valid(maximum) && maximum > 0 ? maximum : 0
  const descriptions = ['Terminadas / testeadas', 'Pasaron Cribado · aprox.', 'Guardadas', 'Validadas (Replay)']
  const title = descriptions.join(' / ') + (!llm && valid(run.total_generated) ? ` · Generadas ${run.total_generated.toLocaleString('es-AR')}` : '')
  return <div className="gen-history-stages" role="group" aria-label={`Etapas ${run.run_id}`} title={title}>
    <span className="gen-history-stage-bars" aria-hidden="true">{stages.map((value, index) => <span className="gen-history-stage-track" key={descriptions[index]}>{valid(value) && <span className="gen-history-stage-fill" style={{ width: `${scale ? Math.min(100, value / scale * 100) : 0}%` }} />}</span>)}</span>
    <span className="gen-history-stage-values">{stages.map((value, index) => <span key={descriptions[index]}>{index > 0 && ' / '}{valid(value) ? <span aria-label={`${descriptions[index]}: ${value.toLocaleString('es-AR')}`}>{value.toLocaleString('es-AR')}</span> : <span className="gen-history-missing" title="Sin datos" aria-label={`${descriptions[index]}: Sin datos`}>—</span>}</span>)}</span>
  </div>
}

// Mismo contrato que loadStatus: sólo los estados terminales se muestran como
// completados; los intermedios siguen en curso y cualquier otro valor se rechaza.
const MILESTONE_STATUS: Record<string, string> = {
  VALIDATED: 'completed',
  COMPLETED_NO_VALIDATED_CANDIDATE: 'completed',
  FAILED: 'error',
  GENERATING: 'generating',
  SHORTLISTED: 'generating',
  VALIDATING: 'generating',
}

async function isLiveMilestone(runId: string): Promise<boolean> {
  try {
    const res = await fetch('/api/generator/llm/runs/active')
    if (!res.ok) return false
    const data = await res.json()
    return data?.active === true && data?.run_id === runId && data?.run_type === 'milestone'
  } catch {
    return false
  }
}

export default function RunHistory({ embedded = false, onViewQuality }: { embedded?: boolean; onViewQuality?: () => void } = {}) {
  const { runHistory, llmHistory, selectedRunId, runId, status, loadHistory, loadRun, deleteRun, selectLLMRun } = useGeneratorStore()
  const [open, setOpen] = useState(false)
  const [histTab, setHistTab] = useState('all')
  const [confirmDeleteId, setConfirmDeleteId] = useState(null)
  const [stateFilter, setStateFilter] = useState('all')
  const [laneFilter, setLaneFilter] = useState('all')
  const [search, setSearch] = useState('')
  const [compared, setCompared] = useState<string[]>([])
  const [showComparison, setShowComparison] = useState(false)
  const selection = useRef(0)

  useEffect(() => {
    loadHistory()
  }, [loadHistory])

  const enriched = (run: any) => ({ ...run, ...((llmHistory || []).find(item => item.run_id === run.run_id) || {}) })
  const rows: any[] = histTab === 'llm' ? (llmHistory || []) : (runHistory || []).map(enriched)
  const displayState = (run: any) => run.milestone_state || run.state || run.status
  const visibleRows = rows.filter(run => (histTab !== 'auto' || getTypeMeta(run) === TYPE_BADGE_META.auto) && (stateFilter === 'all' || displayState(run) === stateFilter) && (laneFilter === 'all' || run.lane === laneFilter) && [run.run_id, run.model, run.lane].some(v => String(v || '').toLowerCase().includes(search.toLowerCase())))
  const selectedRows = compared.map(id => { const run = (runHistory || []).find(item => item.run_id === id); return run ? enriched(run) : (llmHistory || []).find(item => item.run_id === id) }).filter(Boolean)
  const number = (value: unknown) => typeof value === 'number' && Number.isFinite(value) ? value.toLocaleString('es-AR') : '—'
  const type = (run: any) => run.run_type === 'milestone' || run.lane === 'milestone' ? 'LLM · milestone' : getTypeMeta(run).label
  const resolved = (run: any) => resolveRunStatus({ ...run, active: run.run_id === runId && ['started', 'pending', 'in_progress', 'generating', 'backtesting', 'paused', 'running'].includes(status) })
  const statusLabel = (run: any) => resolved(run).label
  const statusClass = (run: any) => ({ positive: 'success', negative: 'loss', warning: 'loss', info: 'neutral', neutral: 'neutral' })[resolved(run).tone]
  const fields: [string, (run: any) => string][] = [
    ['Tipo', type], ['Proveedor / modelo', run => [run.provider, run.model].filter(Boolean).join(' / ') || '—'],
    ['Inicio', run => fmtDate(run.created_at)], ['Fin', run => fmtDate(run.completed_at)],
    ['Estado / motivo', statusLabel],
    ['Iteraciones', run => run.iterations_completed != null && run.max_iterations != null ? `${number(run.iterations_completed)} / ${number(run.max_iterations)}` : number(run.iterations_completed ?? run.iters_total)],
    ['Candidatas', run => number(run.candidates_count ?? (run.run_type === 'llm' ? null : run.total_generated))],
    ['Validadas (Replay)', run => number(run.validated_count)],
    ['Costo (USD)', run => number(run.total_cost_usd)], ['Duración', run => fmtElapsed(run.elapsed_seconds)],
  ]

  const handleLoad = async (run) => {
    const token = ++selection.current
    const busy = () => ['started', 'pending', 'in_progress', 'generating', 'backtesting', 'paused', 'running'].includes(useGeneratorStore.getState().status)
    const isLegacyRun = getTypeMeta(run) === TYPE_BADGE_META.auto || getTypeMeta(run) === TYPE_BADGE_META.manual
    if (busy()) {
      // Como antes: ver resultados AUTO/MANUAL sin reemplazar la identidad del run activo.
      if (isLegacyRun) { await loadRun(run.run_id); return }
      useGeneratorStore.getState().showToast?.('Hay un run activo: esperá a que termine para abrir otro run LLM del historial.', 'info')
      return
    }
    if (run.run_type === 'llm') {
      try {
        // Capabilities dice si es milestone sin provocar un 404 para runs clásicos;
        // si no está disponible (backend viejo, run sin fila) se usa la sonda de siempre.
        const caps = await fetchCapabilities(run.run_id)
        if (token !== selection.current || busy()) return
        if (caps && !caps.milestone) { selectLLMRun(run.run_id); return }
        const res = await fetch(`/api/generator/llm/milestones/${encodeURIComponent(run.run_id)}`)
        if (token !== selection.current || busy()) return
        if (res.status === 404) { selectLLMRun(run.run_id); return }
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        const milestone = await res.json()
        if (token !== selection.current || busy()) return
        let status = MILESTONE_STATUS[milestone?.state as string]
        if (!Array.isArray(milestone.shortlist) || typeof milestone.state !== 'string' || !status) throw new Error('respuesta inválida')
        if (status === 'generating' && !(await isLiveMilestone(run.run_id))) {
          // Un milestone no terminal sin proceso vivo no debe bloquear la UI como "en curso".
          if (token !== selection.current || busy()) return
          status = 'stopped'
          useGeneratorStore.getState().showToast?.(`Milestone en estado ${resolveRunStatus({ state: milestone.state, active: false }).label} sin proceso activo verificable: se muestra como detenido.`, 'info')
        }
        if (token !== selection.current || busy()) return
        const rows = projectMilestoneResults(milestone.shortlist)
        useGeneratorStore.setState({ runId: run.run_id, selectedRunId: run.run_id, runType: 'milestone', results: rows, allResults: rows, status, error: null })
      } catch (err: any) {
        if (token === selection.current) useGeneratorStore.setState({ error: `No se pudo verificar el tipo de run: ${err.message}` })
      }
    } else if (isLegacyRun) {
      useGeneratorStore.setState({ runType: getTypeMeta(run) === TYPE_BADGE_META.auto ? 'auto' : 'manual', runId: run.run_id, status: run.status || 'idle', progress: { ...run, total_strategies: run.total_generated ?? null, tested: run.total_tested, passed: run.total_passed, failed: run.total_failed }, activeRunStartTs: null })
      await loadRun(run.run_id)
    } else {
      useGeneratorStore.setState({ error: 'Tipo de run desconocido; no se puede seleccionar.' })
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
    <section className="gen-history gen-live-card">
      {embedded ? <header className="gen-history-header"><h2>Corridas <span>({rows.length})</span></h2>{onViewQuality && <button type="button" onClick={onViewQuality}>Ver calidad</button>}</header> : <button className="gen-history-heading" onClick={() => setOpen(v => !v)} aria-expanded={open}>Historial de Runs ({rows.length}) {open ? '▲' : '▼'}</button>}
      {(embedded || open) && <>
        <div className="gen-history-controls">
          {['all', 'auto', 'llm'].map(value => <button key={value} aria-pressed={histTab === value} onClick={() => setHistTab(value)}>{value === 'all' ? 'Todos' : value.toUpperCase()}</button>)}
          <label>Estado <select value={stateFilter} onChange={event => setStateFilter(event.target.value)}><option value="all">Todos</option>{Array.from(new Set(rows.map(displayState).filter(Boolean))).map((state: string) => <option key={state} value={state}>{statusLabel(rows.find(run => displayState(run) === state) ?? { status: state })}</option>)}</select></label>
          <label>Carril <select value={laneFilter} onChange={event => setLaneFilter(event.target.value)}><option value="all">Todos</option>{Array.from(new Set(rows.map(run => run.lane).filter(Boolean))).map((lane: string) => <option key={lane} value={lane}>{lane}</option>)}</select></label>
          <label>Buscar <input type="search" value={search} onChange={event => setSearch(event.target.value)} placeholder="Run, modelo o carril" /></label>
          <button onClick={() => histTab === 'llm' ? useGeneratorStore.getState().loadLLMHistory() : loadHistory()}>Recargar</button>
          <button disabled={compared.length < 2 || compared.length > 4} onClick={() => setShowComparison(true)}>Comparar ({compared.length}/4)</button>
          <button disabled={!compared.length} onClick={() => { setCompared([]); setShowComparison(false) }}>Limpiar selección</button>
        </div>
        {visibleRows.length === 0 ? <p className="gen-results-empty">{histTab === 'llm' && stateFilter === 'all' ? 'Sin runs LLM registrados' : 'Sin runs registrados aun'}</p> : <div className="gen-history-scroll"><table aria-label="Corridas"><thead><tr>{['Sel.', 'Run', 'Modo', 'Carril', 'Modelo', 'Estado', 'Iteraciones', 'Etapas · T / C / G / V', 'Validadas', 'Costo', 'Duración', 'Fecha UTC', 'Acciones'].map(label => <th key={label}>{label}</th>)}</tr></thead><tbody>
          {visibleRows.map(run => <tr key={run.run_id} aria-selected={run.run_id === selectedRunId} onClick={() => handleLoad(run)}>
            <td><input type="checkbox" aria-label={`Comparar ${run.run_id}`} checked={compared.includes(run.run_id)} disabled={!compared.includes(run.run_id) && compared.length >= 4} onClick={event => event.stopPropagation()} onChange={event => { const checked = event.target.checked; setShowComparison(true); setCompared(ids => checked ? [...ids, run.run_id] : ids.filter(id => id !== run.run_id)) }} /></td>
            <td><button className="gen-history-link" onClick={event => { event.stopPropagation(); handleLoad(run) }}>{run.run_id}</button>{run.run_type === 'llm' && run.iters_passed != null && run.iters_total != null && <small>{number(run.iters_passed)}/{number(run.iters_total)} candidatas de Cribado · aprox.</small>}{run.run_type !== 'llm' && <small>Modo: {getTypeMeta(run).label} | {number(run.total_passed)}/{number(run.total_tested)} pasaron · aprox.</small>}</td>
            <td>{type(run)}{run.execution && <small>{makerExecutionLabel(run.execution)}</small>}</td><td>{run.lane || '—'}</td><td>{[run.provider, run.model].filter(Boolean).join(' / ') || '—'}</td>
            <td><span title={run.terminal_reason ? milestoneReasonLabel(run.terminal_reason) : undefined} className={`gen-history-status-${statusClass(run)}`}>{statusLabel(run)}</span></td>
            <td>{fields[5][1](run)}</td>
            <td><StageCounts run={run} /></td>
            <td>{number(run.validated_count)}</td><td>{number(run.total_cost_usd)}</td><td>{fmtElapsed(run.elapsed_seconds)}</td><td>{fmtDate(run.created_at)}</td>
            <td><button onClick={event => { event.stopPropagation(); handleLoad(run) }}>Abrir</button> <button aria-label={confirmDeleteId === run.run_id ? `Confirmar eliminación ${run.run_id}` : `Eliminar corrida ${run.run_id}`} title={confirmDeleteId === run.run_id ? 'Confirmar eliminacion' : `Eliminar corrida ${run.run_id}`} onClick={event => handleDelete(event, run.run_id)}>{confirmDeleteId === run.run_id ? 'Confirmar' : 'Eliminar'}</button></td>
          </tr>)}
        </tbody></table></div>}
        {showComparison && selectedRows.length >= 2 && <section aria-label="Comparación de runs"><h3>Comparación descriptiva</h3><p>Sin ranking · Cribado aprox. · Replay separado<HelpPopover label="Ayuda: Comparación de runs">Sin ranking ni ganador. Cribado es aproximado; Replay es evidencia separada.</HelpPopover></p><p>Validada no significa rentabilidad ni aprobación.<HelpPopover label="Ayuda: Validada">Validada (clase) pasó Replay fresco acotado; no significa rentabilidad ni aprobación.</HelpPopover></p><p>Ventana y rechazos: <span className="gen-history-missing">Sin datos · requiere backend</span><HelpPopover label="Ayuda: Ventana histórica y rechazos">Ventana histórica y rechazos: Sin datos · requiere backend</HelpPopover></p><button onClick={() => setShowComparison(false)}>Cerrar comparación</button><div className="gen-history-scroll"><table><thead><tr><th>Campo</th>{selectedRows.map(run => <th key={run.run_id}>{run.run_id}</th>)}</tr></thead><tbody>{fields.map(([label, value]) => <tr key={label}><th>{label}</th>{selectedRows.map(run => <td key={run.run_id}>{value(run)}</td>)}</tr>)}</tbody></table></div></section>}
      </>}
    </section>
  )
}

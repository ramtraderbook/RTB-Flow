import { useState, useEffect, useRef, useId, type CSSProperties } from 'react'
import { fetchCapabilities } from '../../utils/runCapabilities'
import { formatNumber } from '../../utils/format'
import { projectMilestoneResults, useGeneratorStore } from '../../hooks/useGenerator'
import { formatElapsed, terminalElapsed } from './live/LiveKpis'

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
  unknown: { bg: '#1f2937', color: '#9ca3af', label: 'TIPO DESCONOCIDO' },
}

function getTypeMeta(run: any) {
  if (run.run_type === 'llm') return TYPE_BADGE_META.llm
  if (run.run_type === 'manual' || run.mode === 'manual') return TYPE_BADGE_META.manual
  if (run.run_type === 'auto' || run.run_type === 'combinator') return TYPE_BADGE_META.auto
  return TYPE_BADGE_META.unknown
}

function fmtDate(iso: any) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    if (Number.isNaN(d.getTime())) return '—'
    return d.toLocaleDateString('es-AR', { day: '2-digit', month: '2-digit', year: 'numeric' }) +
      ' ' + d.toLocaleTimeString('es-AR', { hour: '2-digit', minute: '2-digit', hour12: false })
  } catch { return iso }
}

function finiteCount(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function firstCount(...values: unknown[]): number | null {
  for (const value of values) {
    const count = finiteCount(value)
    if (count != null) return count
  }
  return null
}

export const STAGE_TITLE = 'Terminadas incluyen fallos. Pasaron Cribado no son filas guardadas. Validada (clase) no es aprobación de ventana completa.'
export const HISTORY_STAGE_LEGEND = 'Terminadas incluyen fallos. Pasaron Cribado no son filas guardadas. Validada (clase) no es aprobación financiera ni de ventana completa.'

function plural(count: number, one: string, many: string): string {
  return `${count.toLocaleString('es-AR')} ${count === 1 ? one : many}`
}

/** iterations_completed includes failures. candidates_count is saved rows, not passes. */
export function stageParts(run: any) {
  const finished = finiteCount(run?.iterations_completed)
  const max = finiteCount(run?.max_iterations)
  const generated = finished == null && run?.run_type !== 'llm' && !run?.lane ? finiteCount(run?.total_generated) : null
  const passes = firstCount(run?.total_passed, run?.passed_count)
  const validated = finiteCount(run?.validated_count)
  const saved = finiteCount(run?.candidates_count)
  const finishedLabel = finished == null
    ? (generated == null ? 'terminadas: no disponible' : plural(generated, 'generada', 'generadas'))
    : max != null ? `${finished.toLocaleString('es-AR')}/${max.toLocaleString('es-AR')} terminadas` : plural(finished, 'terminada', 'terminadas')
  const passLabel = passes == null ? 'Pasaron Cribado: no disponible' : `Pasaron Cribado: ${passes.toLocaleString('es-AR')}`
  const savedLabel = saved == null ? 'filas guardadas: no disponible' : plural(saved, 'fila guardada', 'filas guardadas')
  const validatedLabel = validated == null ? 'validadas: no disponible' : plural(validated, 'validada (clase)', 'validadas (clase)')
  return { finished, generated, passes, saved, validated, finishedLabel, passLabel, savedLabel, validatedLabel }
}

export function stageSummary(run: any): string {
  const parts = stageParts(run)
  return [parts.finishedLabel, parts.passLabel, parts.savedLabel, parts.validatedLabel].join(' · ')
}

const HISTORY_TABLE: CSSProperties = { width: '100%', minWidth: 720 }
const HEADER_WRAP: CSSProperties = { whiteSpace: 'normal', lineHeight: 1.15, overflowWrap: 'anywhere', verticalAlign: 'bottom' }
const DATA_WRAP: CSSProperties = { whiteSpace: 'normal', overflowWrap: 'anywhere', verticalAlign: 'middle' }
const STAGE_CELL: CSSProperties = { whiteSpace: 'nowrap', verticalAlign: 'middle' }
const HEADER_TITLE: Record<string, string> = {
  Generadas: 'Si no hay iteraciones, cuenta estrategias generadas. Si ya hay iteraciones, no se repiten aquí.',
  'Pasaron Cribado': 'Pasaron Cribado no son filas guardadas.',
  Guardadas: 'Filas guardadas no son pases de Cribado.',
  'Validadas (clase)': 'Validada (clase) no es aprobación financiera ni de ventana completa.',
}

function countOrDash(value: number | null): string {
  return value == null ? '—' : value.toLocaleString('es-AR')
}

export function costLabel(value: unknown): string {
  return finiteCount(value) == null ? 'no disponible' : `${formatNumber(value as number, 3)} USD`
}

export function durationLabel(run: any): string {
  const elapsed = finiteCount(run?.elapsed_seconds)
  const start = Date.parse(run?.created_at)
  const end = Date.parse(run?.completed_at)
  const span = Number.isFinite(start) && Number.isFinite(end) && end >= start ? (end - start) / 1000 : null
  if (elapsed != null && elapsed > 0) return formatElapsed(elapsed)
  if (span != null && span > 0) return formatElapsed(span)
  if (elapsed === 0 && span === 0) return formatElapsed(0)
  return 'no disponible'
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
  const legendId = useId()
  const { runHistory, llmHistory, selectedRunId, loadHistory, loadRun, deleteRun, selectLLMRun } = useGeneratorStore()
  const [open, setOpen] = useState(false)
  const [histTab, setHistTab] = useState('all')
  const [confirmDeleteId, setConfirmDeleteId] = useState(null)
  const [stateFilter, setStateFilter] = useState('all')
  const [compared, setCompared] = useState<string[]>([])
  const [showComparison, setShowComparison] = useState(false)
  const selection = useRef(0)

  useEffect(() => {
    loadHistory()
  }, [loadHistory])

  const enriched = (run: any) => ({ ...run, ...((llmHistory || []).find(item => item.run_id === run.run_id) || {}) })
  const rows: any[] = histTab === 'llm' ? (llmHistory || []) : (runHistory || []).map(enriched)
  const displayState = (run: any) => run.milestone_state || run.state || run.status
  const visibleRows = rows.filter(run => (histTab !== 'auto' || ['auto', 'combinator'].includes(run.run_type)) && (stateFilter === 'all' || displayState(run) === stateFilter))
  const mergedRuns = new Map<string, any>()
  for (const run of [...(runHistory || []), ...(llmHistory || [])]) {
    if (run?.run_id) mergedRuns.set(run.run_id, { ...(mergedRuns.get(run.run_id) || {}), ...run })
  }
  const selectedRows = compared.map(id => mergedRuns.get(id)).filter(Boolean)
  const number = (value: unknown) => typeof value === 'number' && Number.isFinite(value) ? value.toLocaleString('es-AR') : '—'
  const type = (run: any) => run.run_type === 'milestone' || run.lane === 'milestone' ? 'LLM · milestone' : getTypeMeta(run).label
  const statusLabel = (run: any) => ({ VALIDATED: 'Validada', COMPLETED_NO_VALIDATED_CANDIDATE: 'Sin candidata validada', FAILED: 'Rechazada', completed: 'Completada', started: 'En curso', running: 'En curso', generating: 'En curso', backtesting: 'En curso', GENERATING: 'En curso', SHORTLISTED: 'En curso', VALIDATING: 'En curso', paused: 'Pausada', stopped: 'Detenida', error: 'Fallida', failed: 'Fallida' }[displayState(run)] || displayState(run) || '—')
  const statusClass = (run: any) => ['VALIDATED', 'completed'].includes(run.milestone_state || run.status) ? 'success' : ['FAILED', 'COMPLETED_NO_VALIDATED_CANDIDATE', 'error', 'failed'].includes(run.milestone_state || run.status) ? 'loss' : 'neutral'
  const fields: [string, (run: any) => string][] = [
    ['Tipo', type], ['Proveedor / modelo', run => [run.provider, run.model].filter(Boolean).join(' / ') || '—'],
    ['Inicio', run => fmtDate(run.created_at)], ['Fin', run => fmtDate(run.completed_at)],
    ['Estado / motivo', statusLabel],
    ['Iteraciones', run => run.iterations_completed != null && run.max_iterations != null ? `${number(run.iterations_completed)} / ${number(run.max_iterations)}` : number(run.iterations_completed ?? run.iters_total)],
    ['Etapas', stageSummary],
    ['Costo (USD)', run => costLabel(run.total_cost_usd)],
    ['Duración', durationLabel],
  ]
  const leading = fields.slice(0, 6)
  const trailing = fields.slice(7)
  const stageColumns: [string, (run: any) => string, (run: any) => string][] = [
    ['Generadas', run => {
      const parts = stageParts(run)
      return parts.finished != null || parts.generated == null ? '—' : parts.generated.toLocaleString('es-AR')
    }, run => stageParts(run).finished != null ? 'Iteraciones ya informadas.' : stageParts(run).finishedLabel],
    ['Pasaron Cribado', run => countOrDash(stageParts(run).passes), run => stageParts(run).passLabel],
    ['Guardadas', run => countOrDash(stageParts(run).saved), run => stageParts(run).savedLabel],
    ['Validadas (clase)', run => countOrDash(stageParts(run).validated), run => stageParts(run).validatedLabel],
  ]

  const handleLoad = async (run) => {
    const token = ++selection.current
    const busy = () => ['started', 'generating', 'backtesting', 'paused', 'running'].includes(useGeneratorStore.getState().status)
    const isLegacyRun = run.run_type === 'combinator' || run.run_type === 'auto' || run.run_type === 'manual'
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
          useGeneratorStore.getState().showToast?.(`Milestone en estado ${milestone.state} sin proceso activo verificable: se muestra como detenido.`, 'info')
        }
        if (token !== selection.current || busy()) return
        const rows = projectMilestoneResults(milestone.shortlist)
        useGeneratorStore.setState({ runId: run.run_id, selectedRunId: run.run_id, runType: 'milestone', results: rows, allResults: rows, status, error: null })
      } catch (err: any) {
        if (token === selection.current) useGeneratorStore.setState({ error: `No se pudo verificar el tipo de run: ${err.message}` })
      }
    } else if (isLegacyRun) {
      useGeneratorStore.setState({ runType: run.mode === 'manual' || run.run_type === 'manual' ? 'manual' : 'auto', runId: run.run_id })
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
          <label>Estado <select value={stateFilter} onChange={event => setStateFilter(event.target.value)}><option value="all">Todos</option>{Array.from(new Set(rows.map(displayState).filter(Boolean))).map((state: string) => <option key={state} value={state}>{statusLabel({ status: state })}</option>)}</select></label>
          <button onClick={() => histTab === 'llm' ? useGeneratorStore.getState().loadLLMHistory() : loadHistory()}>Recargar</button>
          <button disabled={compared.length < 2 || compared.length > 4} onClick={() => setShowComparison(true)}>Comparar ({compared.length}/4)</button>
        </div>
        {visibleRows.length === 0 ? <p className="gen-results-empty">{histTab === 'llm' && stateFilter === 'all' ? 'Sin runs LLM registrados' : 'Sin runs registrados aun'}</p> : <><p id={legendId} title={STAGE_TITLE} style={{ margin: '0 0 6px', color: '#94a3b8', fontSize: 11, lineHeight: 1.3 }}>{HISTORY_STAGE_LEGEND}</p><div className="gen-history-scroll"><table style={HISTORY_TABLE} aria-describedby={legendId}><thead><tr><th scope="col" style={HEADER_WRAP}>Comparar</th><th scope="col" style={HEADER_WRAP}>Run</th>{leading.map(([label]) => <th key={label} scope="col" style={HEADER_WRAP}>{label}</th>)}{stageColumns.map(([label]) => <th key={label} scope="col" style={HEADER_WRAP} title={HEADER_TITLE[label]}>{label}</th>)}{trailing.map(([label]) => <th key={label} scope="col" style={HEADER_WRAP}>{label}</th>)}<th scope="col" style={HEADER_WRAP}>Acción</th></tr></thead><tbody>
          {visibleRows.map(run => <tr key={run.run_id} aria-selected={run.run_id === selectedRunId} onClick={() => handleLoad(run)}>
            <td><input type="checkbox" aria-label={`Comparar ${run.run_id}`} checked={compared.includes(run.run_id)} disabled={!compared.includes(run.run_id) && compared.length >= 4} onClick={event => event.stopPropagation()} onChange={event => { setShowComparison(false); setCompared(ids => event.target.checked ? [...ids, run.run_id] : ids.filter(id => id !== run.run_id)) }} /></td>
            <td style={DATA_WRAP}><button className="gen-history-link" style={DATA_WRAP} onClick={event => { event.stopPropagation(); handleLoad(run) }}>{run.run_id}</button>{run.run_type !== 'llm' && <small>Modo: {run.mode?.toUpperCase() || '—'} | {number(run.total_passed)}/{number(run.total_tested)} pasaron</small>}</td>
            {leading.map(([label, value], index) => <td key={label} style={index === 5 ? STAGE_CELL : DATA_WRAP} className={index >= 5 ? 'gen-history-number' : undefined}>{index === 0 || index === 4 ? <span title={index === 4 ? run.terminal_reason || undefined : undefined} className={`gen-results-badge${index === 4 ? ` gen-history-status-${statusClass(run)}` : ''}`}>{value(run)}</span> : value(run)}</td>)}
            {stageColumns.map(([label, text, name]) => <td key={label} className="gen-history-number" style={STAGE_CELL} aria-label={name(run)} title={name(run)}>{text(run)}</td>)}
            {trailing.map(([label, value]) => <td key={label} className="gen-history-number" style={DATA_WRAP}>{value(run)}</td>)}
            <td><button aria-label={confirmDeleteId === run.run_id ? `Confirmar eliminación ${run.run_id}` : `Eliminar corrida ${run.run_id}`} title={confirmDeleteId === run.run_id ? 'Confirmar eliminacion' : `Eliminar corrida ${run.run_id}`} onClick={event => handleDelete(event, run.run_id)}>{confirmDeleteId === run.run_id ? 'Confirmar' : <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 4v5m4-5v5" /></svg>}</button></td>
          </tr>)}
        </tbody></table></div></>}
        {showComparison && selectedRows.length >= 2 && <section aria-label="Comparación de runs"><h3>Comparación descriptiva</h3><p>Sin ranking ni ganador. Cribado es aproximado; Replay es evidencia separada.</p><div className="gen-history-scroll"><table><thead><tr><th>Campo</th>{selectedRows.map(run => <th key={run.run_id}>{run.run_id}</th>)}</tr></thead><tbody>{fields.map(([label, value]) => <tr key={label}><th>{label}</th>{selectedRows.map(run => <td key={run.run_id}>{value(run)}</td>)}</tr>)}</tbody></table></div></section>}
      </>}
    </section>
  )
}

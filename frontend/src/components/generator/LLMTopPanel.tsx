import { useEffect, useState } from 'react'
import CandidateDetailPanel from './CandidateDetailPanel'
import HelpPopover from './HelpPopover'
import { useGeneratorStore } from '../../hooks/useGenerator'
import { formatNumber } from '../../utils/format'
import { fmtRatio } from '../../utils/metricFormat'

const fmt = (v: any, d = 2) => v == null ? '—' : formatNumber(v, d)

type Props = { topResults?: any[]; onSelectIteration?: any; milestoneStatus?: any; parentOwnsAlert?: boolean; classicPreview?: boolean }

export default function LLMTopPanel(props: Props) {
  const runId = useGeneratorStore((s) => s.runId)
  const runType = useGeneratorStore((s) => s.runType)
  return <RunTopPanel key={JSON.stringify([runId, runType])} {...props} />
}

function RunTopPanel({ topResults, onSelectIteration, milestoneStatus, parentOwnsAlert = false, classicPreview = false }: Props) {
  const [selected, setSelected] = useState<{ id: number | string; runId: string | null } | null>(null)
  const [direction, setDirection] = useState('')
  const [search, setSearch] = useState('')
  const [state, setState] = useState('')
  const [lookup, setLookup] = useState('')
  const [lookupId, setLookupId] = useState<string | null>(null)
  const [saved, setSaved] = useState<any[] | null>(null)
  const [savedError, setSavedError] = useState(false)
  const isMilestone = useGeneratorStore((s) => s.runType === 'milestone')
  const runId = useGeneratorStore((s) => s.runId)
  const iterations = useGeneratorStore((s) => s.llmIterations)
  const iterationsError = useGeneratorStore((s) => s.llmIterationsError)
  const current = isMilestone ? [] : iterations.filter(iter => iter.run_id === runId)
  const unlinked = current.some(iter => iter.outcome === 'pass' && iter.strategy_id == null)
  useEffect(() => { setSelected(null); setLookup(''); setLookupId(null); setSaved(null); setSavedError(false) }, [runId, isMilestone])
  useEffect(() => {
    if (!runId || isMilestone || !unlinked) return
    let active = true
    fetch(`/api/generator/runs/${encodeURIComponent(runId)}/strategies?passed_only=true`)
      .then(res => { if (!res.ok) throw new Error('unavailable'); return res.json() })
      .then(data => { if (!Array.isArray(data)) throw new Error('invalid'); if (active) setSaved(data) })
      .catch(() => { if (active) setSavedError(true) })
    return () => { active = false }
  }, [runId, isMilestone, unlinked])
  const candidates = isMilestone ? (topResults || []) : current.filter(iter => iter.strategy_id != null && iter.passes_filters === 1 && iter.outcome === 'pass')
  if (!isMilestone && (unlinked || iterationsError)) return <section className="gen-results-card">
    {iterationsError ? <p role={parentOwnsAlert ? undefined : 'alert'}>No se pudieron cargar las iteraciones; cantidad de candidatas no disponible.</p> : <p>Vínculo de iteraciones a estrategias no disponible; cantidad de candidatas no disponible.</p>}
    {saved && <><p>Estrategias guardadas de la corrida (orden no financiero): {saved.length}</p>{saved.slice().sort((a, b) => String(a.id).localeCompare(String(b.id), undefined, { numeric: true })).map(item => <button key={item.id} type="button" onClick={() => setLookupId(String(item.id))}>Ver detalle de {item.strategy_name || item.id}</button>)}</>}
    {savedError && <p>Listado completo de estrategias no disponible.</p>}
    <form onSubmit={event => { event.preventDefault(); if (/^\d+$/.test(lookup)) setLookupId(lookup) }}><label>ID de estrategia <input value={lookup} onChange={event => setLookup(event.target.value)} /></label><button type="submit">Buscar estrategia</button></form>
    {lookupId && (!saved && !savedError && unlinked ? <div role="status">Cargando listado de estrategias…</div> : saved && !saved.some(item => String(item.id) === lookupId) ? <div role="status">Detalle de estrategia no disponible para esta corrida.</div> : <CandidateDetailPanel key={lookupId} strategyId={lookupId} expectedRunId={runId} onBack={() => setLookupId(null)} />)}
  </section>
  const rows = candidates.map((row, index) => {
    const source = isMilestone ? milestoneStatus?.shortlist?.find(item => item.strategy_id === row.strategy_id) : null
    const item = source ? { ...row, ...source, metrics: { profit_factor: source.profit_factor, win_rate: source.win_rate, max_drawdown_pct: source.max_drawdown_pct } } : !isMilestone ? { ...row, metrics: { profit_factor: row.profit_factor, win_rate: row.win_rate, max_drawdown_pct: row.max_drawdown_pct } } : row
    const ranked = (milestoneStatus?.attempts || []).filter(a => a.rank === item.rank)
    const attempt = ranked.length && ranked.every(a => Number.isInteger(a.attempt_no)) ? ranked.reduce((a, b) => a.attempt_no > b.attempt_no ? a : b) : ranked.at(-1)
    const identityOk = attempt && (attempt.strategy_id == null || attempt.strategy_id === (item.strategy_id ?? item.id)) && (attempt.run_id == null || attempt.run_id === runId) && (item.run_id == null || item.run_id === runId)
    const validated = item.result_class === 'VALIDATED' || (milestoneStatus?.candidate?.strategy_id != null && milestoneStatus.candidate.strategy_id === item.strategy_id)
    const projected = Object.hasOwn(item, 'replay_metrics') || Object.hasOwn(item, 'replay_status') || Object.hasOwn(item, 'replay_reason')
    const status = projected ? item.replay_status : identityOk ? attempt?.status : null
    const badge = !isMilestone ? 'Cribado aprox.' : validated ? 'Validada' : status === 'REJECTED' ? 'Rechazada' : 'Lista corta'
    const receipt = !projected && identityOk && ['REJECTED', 'ACCEPTED'].includes(attempt.status) ? attempt.receipt : null
    const object = (value: any) => value !== null && typeof value === 'object' && !Array.isArray(value)
    const equal = (a: any, b: any): boolean => {
      if (a === b) return true
      if (Array.isArray(a) || Array.isArray(b)) return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((value, index) => equal(value, b[index]))
      if (!object(a) || !object(b)) return false
      const keys = Object.keys(a)
      return keys.length === Object.keys(b).length && keys.every(key => Object.hasOwn(b, key) && equal(a[key], b[key]))
    }
    const direct = receipt?.metrics
    const nested = receipt?.verified_receipt?.metrics
    const hasVerified = object(receipt) && Object.hasOwn(receipt, 'verified_receipt')
    const bound = attempt && (Object.hasOwn(attempt, 'expected_binding') || Object.hasOwn(receipt || {}, 'expected_binding_sha256') || Object.hasOwn(receipt?.verified_receipt || {}, 'expected_binding_sha256'))
    const rawMetrics = projected ? item.replay_metrics : bound ? undefined : hasVerified
      ? object(receipt.verified_receipt) && object(nested) && (!Object.hasOwn(receipt, 'metrics') || equal(direct, nested)) ? nested : undefined
      : object(direct) ? direct : undefined
    const number = (v: any) => v === 'Infinity' && projected ? Infinity : typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : undefined
    const replayMetrics = object(rawMetrics) ? { ...rawMetrics, profit_factor: number(rawMetrics.profit_factor), profit_factor_haircut: number(rawMetrics.profit_factor_haircut) } : undefined
    return { item, index, badge, reason: projected ? item.replay_reason : status === 'REJECTED' ? receipt?.reason : undefined, replayMetrics }
  }).filter(({ item, badge }) => (!direction || item.direction === direction) && (!state || badge === state) && String(item.strategy_name ?? '').toLowerCase().includes(search.toLowerCase()))
  if (!isMilestone) rows.sort((a, b) => {
    const iteration = (item: any) => {
      const value = item.iteration_number ?? item.iteration
      return typeof value === 'number' && Number.isFinite(value) ? value : Infinity
    }
    return (iteration(a.item) - iteration(b.item)) || String(a.item.created_at ?? '').localeCompare(String(b.item.created_at ?? '')) || String(a.item.id ?? a.item.strategy_id ?? a.item.strategy_name ?? '').localeCompare(String(b.item.id ?? b.item.strategy_id ?? b.item.strategy_name ?? ''), undefined, { numeric: true })
  })
  const selectedRow = selected?.runId === runId ? rows.find(({ item }) => item.strategy_id === selected.id) : undefined
  const select = (iter: any) => {
    if ((isMilestone || classicPreview) && iter.strategy_id != null) setSelected(previous => previous?.runId === runId && previous.id === iter.strategy_id ? null : { id: iter.strategy_id, runId })
    if (!isMilestone) onSelectIteration?.(iter)
  }
  return <section className={`gen-results-card${rows.length === 0 ? ' gen-results-card-empty' : ''}`}>
    <h2>Estrategias <HelpPopover label="Ayuda: Orden de estrategias">{isMilestone ? 'Orden de la lista corta' : `${candidates.length} candidatas con estrategia en iteraciones · Orden por iteración (no financiero)`}; Cribado solo prefiltra y no constituye aprobación financiera.</HelpPopover></h2>
    <p>{isMilestone ? 'Lista corta' : `${candidates.length} candidatas · orden por iteración (no financiero)`} · Cribado no es aprobación financiera.</p>
    <div className="gen-results-filters"><label>Estado <select value={state} onChange={event => setState(event.target.value)}><option value="">Todos</option><option>Validada</option><option>Rechazada</option><option>Lista corta</option><option>Cribado aprox.</option></select></label>
    <label>Dirección <select value={direction} onChange={event => setDirection(event.target.value)}><option value="">Todas</option><option>LONG</option><option>SHORT</option></select></label><label>Buscar <input value={search} onChange={event => setSearch(event.target.value)} /></label></div>
    <div className="gen-results-scroll"><table aria-label="Estrategias" className="gen-results-table">
      <thead><tr><th className="gen-results-sticky-identity">Candidata</th><th colSpan={2} aria-hidden="true"></th><th colSpan={5}>Cribado aprox.</th><th colSpan={1}>Replay Nautilus</th><th className="gen-results-sticky-actions">Acciones</th></tr><tr><th className="gen-results-sticky-identity">Rango / estrategia</th><th>Dir.</th><th>Estado</th><th>PF aprox. (Cribado)</th><th>WR aprox. (Cribado)</th><th>Max DD aprox. (Cribado)</th><th>Trades aprox. (Cribado)</th><th>Fitness aprox. (Cribado)</th><th>PF Replay</th><th className="gen-results-sticky-actions">Acciones</th></tr></thead>
      <tbody>{rows.length === 0 && <tr><td colSpan={10}>{candidates.length === 0 ? 'Sin candidatas de Cribado aún.' : 'Sin estrategias para estos filtros.'}</td></tr>}{rows.map(({ item: iter, index, badge, reason }) => {
        const m = iter.metrics || {}
        return <tr key={iter.id || index} onClick={() => select(iter)}>
          <td className="gen-results-sticky-identity">#{isMilestone ? (iter.rank ?? index + 1) : (iter.iteration_number ?? iter.iteration ?? '—')} · <span>{iter.strategy_name || '—'}</span></td><td title={iter.direction == null ? 'no informado por la API' : undefined}>{iter.direction || '—'}</td>
          <td><span className="gen-results-badge">{badge}</span>{badge === 'Rechazada' && reason && <div>{reason}</div>}</td>
          <td title={m.profit_factor == null ? 'no informado por la API' : undefined}>{fmtRatio(m.profit_factor)}</td><td title={m.win_rate == null ? 'no informado por la API' : undefined}>{m.win_rate == null ? '—' : `${fmt(m.win_rate, 1)}%`}</td><td title={m.max_drawdown_pct == null ? 'no informado por la API' : undefined}>{m.max_drawdown_pct == null ? '—' : `${fmt(m.max_drawdown_pct, 1)}%`}</td><td title={iter.total_trades == null ? 'no informado por la API' : undefined}>{iter.total_trades == null ? '—' : fmt(iter.total_trades, 0)}</td><td title={iter.fitness_score == null ? 'no informado por la API' : undefined}>{fmt(iter.fitness_score, 3)}</td><td title={iter.replay_pf == null ? 'no informado por la API' : undefined}>{fmtRatio(iter.replay_pf)}</td>
          <td className="gen-results-sticky-actions"><button className="gen-results-detail" type="button" onClick={event => { event.stopPropagation(); select(iter) }} aria-label={`Ver detalle de ${iter.strategy_name || 'candidata'}`} aria-expanded={iter.strategy_id != null && selectedRow?.item.strategy_id === iter.strategy_id}>Ver detalle</button></td>
        </tr>
      })}</tbody>
    </table></div>
    <aside className={`llm-results-preview${selectedRow ? '' : ' llm-results-preview-empty'}`} aria-label="Vista previa de candidata">
      {selectedRow && selected ? <CandidateDetailPanel key={String(selected.id)} strategyId={selected.id} expectedRunId={runId} onBack={() => setSelected(null)}
        candidate={selectedRow.item} badge={selectedRow.badge} reason={selectedRow.reason} replayMetrics={selectedRow.replayMetrics}
        designWindow={milestoneStatus?.design_window} holdoutWindow={milestoneStatus?.holdout_window} /> : 'Seleccioná una candidata'}
    </aside>
  </section>
}

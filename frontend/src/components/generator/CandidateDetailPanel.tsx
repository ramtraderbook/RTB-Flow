import { Fragment as ReactFragment, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { useGeneratorStore } from '../../hooks/useGenerator'
import { getReplayValidationState, startReplayValidation, subscribeReplayValidation } from '../../utils/replayValidationStore'
import HelpPopover from './HelpPopover'
import LLMReasoningPanel from './LLMReasoningPanel'
import ReplayApprovalPanel from './ReplayApprovalPanel'
import SearchRiskCard from './SearchRiskCard'
import StrategyTradesPanel from './StrategyTradesPanel'
import EquityCurveChart from './EquityCurveChart'
import { formatNumber } from '../../utils/format'
import { fmtRatio } from '../../utils/metricFormat'
import { tfColor } from '../../utils/colors'
import './CandidateDetailPanel.css'

/** Load the persisted strategy, never the currently selected run's config. */
type Props = { strategyId: number | string; expectedRunId: string | null | undefined; showDetails?: boolean; onBack?: () => void; candidate?: any; badge?: string; reason?: string; replayMetrics?: any; designWindow?: any; holdoutWindow?: any }

export default function CandidateDetailPanel(props: Props) {
  return <CandidateDetail key={JSON.stringify([props.expectedRunId, props.strategyId])} {...props} />
}

function CandidateDetail({ strategyId, expectedRunId, showDetails = true, onBack, candidate, badge, reason, replayMetrics, designWindow, holdoutWindow }: Props) {
  const [detail, setDetail] = useState<any>(null)
  const [error, setError] = useState('')
  const [risk, setRisk] = useState<Parameters<typeof SearchRiskCard>[0]['risk'] | null>(null)
  const [research, setResearch] = useState<{ id: string; data: any } | null>(null)
  const [saving, setSaving] = useState(false)
  const [showTrades, setShowTrades] = useState(false)
  const [tab, setTab] = useState(0)
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([])
  const saveLock = useRef(false)
  const saveStrategy = useGeneratorStore((s) => s.saveStrategy)
  const downloadYaml = useGeneratorStore((s) => s.downloadYaml)
  const replay = useSyncExternalStore(subscribeReplayValidation, () => getReplayValidationState(strategyId))

  useEffect(() => {
    let current = true
    setDetail(null)
    setRisk(null)
    setError('')
    fetch(`/api/generator/strategies/${strategyId}/search-risk`)
      .then((response) => { if (!response.ok) throw new Error('risk unavailable'); return response.json() })
      .then((data) => { if (current && data?.attempts && data?.robustness && Array.isArray(data?.sample_warnings)) setRisk(data) })
      .catch(() => { if (current) setRisk(null) })
    fetch(`/api/generator/strategies/${strategyId}`)
      .then((response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        return response.json()
      })
      .then((data) => { if (current) setDetail(data) })
      .catch(() => { if (current) setError('Detalle de estrategia no disponible.') })
    return () => { current = false }
  }, [strategyId])

  useEffect(() => {
    let current = true
    setResearch(null)
    const isObject = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value)
    fetch(`/api/generator/strategies/${strategyId}/research`)
      .then((response) => { if (!response.ok) throw new Error('research unavailable'); return response.json() })
      .then((data) => { if (current && isObject(data) && isObject(data.research) && isObject(data.yaml) && isObject(data.screening) && isObject(data.fresh_replay)) setResearch({ id: String(strategyId), data }) })
      .catch(() => { if (current) setResearch(null) })
    return () => { current = false }
  }, [strategyId, replay.phase, replay.approval])

  if (!expectedRunId) return <div role="status">Detalle de estrategia no disponible para esta corrida.</div>
  if (error) return <div role="alert">{error}</div>
  if (!detail) return <div role="status">Cargando detalle…</div>
  if (detail.id == null || String(detail.id) !== String(strategyId) || !detail.run_id || detail.run_id !== expectedRunId) return <div role="status">Detalle de estrategia no disponible para esta corrida.</div>
  const object = (value: any): Record<string, any> => value && typeof value === 'object' && !Array.isArray(value) ? value : {}
  const fitness = object(detail.fitness_json)
  const metrics = { ...fitness, ...object(detail.metrics), ...object(fitness.metrics) }
  const approval = replay.approval ?? fitness.replay_approval
  const rejected = approval?.verdict === 'REJECTED'
  const validIdentity = true
  const handleSave = async () => {
    if (!validIdentity || rejected || replay.phase || saveLock.current) return
    saveLock.current = true
    setSaving(true)
    try { await saveStrategy(strategyId, detail.strategy_name) } finally { saveLock.current = false; setSaving(false) }
  }
  const timeframe = candidate?.timeframe ?? detail.timeframe
  const windowLabel = (window: any) => {
    const from = window?.from ?? window?.date_from
    const to = window?.to ?? window?.date_to
    return from && to ? `${from} → ${to}` : 'Sin datos'
  }
  const display = (value: any) => value == null || value === '' ? 'Sin datos' : typeof value === 'number' ? formatNumber(value, 2) : typeof value === 'boolean' ? (value ? 'Activo' : 'Inactivo') : typeof value === 'string' ? value : JSON.stringify(value)
  const conditions = (value: any) => Array.isArray(value) ? value : Array.isArray(value?.conditions) ? value.conditions : []
  const required = conditions(detail.required_conditions)
  const optional = conditions(detail.optional_conditions)
  const tabs = ['Resumen', 'Aprobación y riesgo', 'YAML']
  const researchData = research?.id === String(strategyId) ? research.data : null
  return (
    <div className="gen-detail candidate-detail">
      {showDetails && <header className="gen-detail-header">
        {onBack && <button type="button" className="gen-results-detail" onClick={onBack}>← Volver a resultados</button>}
        <h2>{detail.strategy_name || candidate?.strategy_name || 'Sin datos'}</h2>
        {badge && <span className="gen-results-badge">{badge}</span>}
        <span>{candidate?.direction ?? detail.direction ?? 'Sin datos'}</span>
        <span style={{ color: timeframe ? tfColor(timeframe) : undefined }}>{timeframe ?? 'Sin datos'}</span>
        {approval?.verdict && <span>Aprobación: {approval.verdict}</span>}
        {typeof candidate?.replay_trades === 'number' && candidate.replay_trades < 30 && <span>⚠ pocos trades (&lt;30) · Replay acotado: {candidate.replay_trades}</span>}
        <button type="button" onClick={() => setTab(2)}>Ver YAML</button>
        <button type="button" onClick={() => downloadYaml(strategyId, detail.strategy_name)}>Descargar YAML</button>
        <button type="button" onClick={handleSave} disabled={rejected || !!replay.phase || saving}>Guardar estrategia</button>
        <button type="button" disabled={!!replay.phase} onClick={() => void startReplayValidation(strategyId, detail.run_id)}>{approval ? 'Validar de nuevo con Replay completo' : 'Validar con Replay completo'}</button>
        <span>VALIDATED: no implica aprobación ni rentabilidad.<HelpPopover label="Ayuda: VALIDATED">VALIDATED: Replay fresco acotado; no implica aprobación ni rentabilidad.</HelpPopover></span>
      </header>}
      <div className={showDetails ? 'candidate-detail-grid' : undefined}>
      <aside className={showDetails ? 'candidate-detail-left' : undefined}>
      {showDetails && <div role="tablist" aria-label="Detalle" className="candidate-detail-tabs">{tabs.map((label, index) => <button key={label} ref={node => { tabRefs.current[index] = node }} type="button" role="tab" id={`candidate-tab-${index}`} aria-controls={`candidate-panel-${index}`} aria-selected={tab === index} tabIndex={tab === index ? 0 : -1} onClick={() => setTab(index)} onKeyDown={event => {
        let next = index
        if (event.key === 'ArrowRight') next = (index + 1) % tabs.length
        else if (event.key === 'ArrowLeft') next = (index + tabs.length - 1) % tabs.length
        else if (event.key === 'Home') next = 0
        else if (event.key === 'End') next = tabs.length - 1
        else return
        event.preventDefault(); setTab(next); tabRefs.current[next]?.focus()
      }}>{label}</button>)}</div>}
      {showDetails && <div role="tabpanel" id="candidate-panel-0" aria-labelledby="candidate-tab-0" hidden={tab !== 0}>
        <section><h3>Tesis · Hipótesis</h3><p>{display(detail.hypothesis_card?.card?.thesis ?? detail.thesis ?? candidate?.thesis)}</p></section>
        <section><h3>Condiciones</h3><table aria-label="Condiciones"><thead><tr><th>Indicador</th><th>TF</th><th>Operador</th><th>Valor</th></tr></thead><tbody>{[['Requeridas · todas (AND)', required], ['Opcionales', optional]].map(([label, rows]: any) => <ReactFragment key={label}><tr><th colSpan={4}>{label}</th></tr>{rows.length ? rows.map((row: any, i: number) => <tr key={i}><td>{display(row.indicator)}</td><td style={{ color: row.timeframe ? tfColor(row.timeframe) : undefined }}>{display(row.timeframe)}</td><td>{display(row.operator)}</td><td>{display(row.value)}</td></tr>) : <tr><td colSpan={4}>Sin datos</td></tr>}</ReactFragment>)}</tbody></table></section>
        <section><h3>Salidas</h3><div>{detail.exit_config ? Object.entries(object(detail.exit_config)).map(([key, value]) => <div key={key}>{key}: {display(value)}</div>) : 'Sin datos'}</div></section>
        <section aria-label="Replay Nautilus (fresco)"><h3>Evidencia</h3><div>Ventana de diseño: {windowLabel(designWindow)}</div><div>Holdout: {windowLabel(holdoutWindow)}</div><div>Vínculo YAML: {display(researchData?.fresh_replay?.yaml_binding)}</div><div>SHA-256 canónico: {display(researchData?.yaml?.canonical_sha256)}</div><div>SHA-256 raw: {display(researchData?.yaml?.raw_sha256)}</div><div>Fingerprint: {display(researchData?.research?.thesis_fingerprint)}</div></section>
      </div>}
      <div {...(showDetails ? { role: 'tabpanel', id: 'candidate-panel-1', 'aria-labelledby': 'candidate-tab-1', hidden: tab !== 1 } : {})}>
      {!validIdentity && <div role="alert">Identidad o run de la estrategia no disponible.</div>}
      <section className="gen-detail-card" aria-label="Replay Nautilus (fresco)">
        <h3>Replay Nautilus (fresco)</h3>
        {candidate && <div className="gen-detail-evidence">
          <div>PF Replay: <strong>{replayMetrics?.profit_factor == null ? '—' : fmtRatio(replayMetrics.profit_factor)}</strong></div>
          <div>Trades Replay: <strong>{candidate.replay_trades ?? 'Sin datos'}</strong></div>
          <div>PF ajustado por costes / haircut: <strong>{replayMetrics?.profit_factor_haircut == null ? 'Sin datos' : fmtRatio(replayMetrics.profit_factor_haircut)}</strong></div>
          <div>Ventana de diseño: {windowLabel(designWindow)}</div>
          <div>Holdout: {windowLabel(holdoutWindow)}</div>
          <div>Veredicto milestone: {badge ?? 'Sin datos'}{reason ? ` · ${reason}` : ''}</div>
        </div>}
        <ReplayApprovalPanel strategyId={validIdentity ? strategyId : null} runId={validIdentity ? detail.run_id : null} initialApproval={approval} />
      </section>
      {risk ? <SearchRiskCard risk={risk} /> : <div><span>Riesgo de búsqueda: sin evidencia</span><HelpPopover label="Ayuda: Riesgo de búsqueda">Riesgo de búsqueda: sin evidencia disponible.</HelpPopover></div>}
      </div>
      {showDetails && <div role="tabpanel" id="candidate-panel-2" aria-labelledby="candidate-tab-2" hidden={tab !== 2}><button type="button" onClick={() => navigator.clipboard.writeText(detail.yaml_content ?? '')} disabled={!detail.yaml_content}>Copiar</button> <button type="button" onClick={() => downloadYaml(strategyId, detail.strategy_name)}>Descargar YAML</button><pre>{detail.yaml_content || 'Sin datos'}</pre></div>}
      {research?.id === String(strategyId) && <section aria-label="Registro de investigación">
        <h3>Registro de investigación</h3>
        <div>Hipótesis: {research.data.hypothesis_id ?? 'Sin datos'}</div>
        <div>Arquetipo: {research.data.research.archetype ?? 'Sin datos'}</div>
        <div>Fingerprint: {research.data.research.thesis_fingerprint ?? 'Sin datos'}</div>
        <div>SHA-256 raw: {research.data.yaml.raw_sha256 ?? 'Sin datos'}</div>
        <div>SHA-256 canónico: {research.data.yaml.canonical_sha256 ?? 'Sin datos'}</div>
        <div>Cribado: {research.data.screening.result_class ?? 'Sin datos'} · {research.data.screening.eligibility ?? 'Sin datos'}</div>
        <div>Replay: {research.data.fresh_replay.result_class ?? 'Sin datos'} · {research.data.fresh_replay.approval ?? 'Sin datos'}</div>
        <div>Vínculo YAML: {research.data.fresh_replay.yaml_binding ?? 'Sin datos'}{research.data.fresh_replay.yaml_binding !== 'VERIFIED' ? ' · no verificado' : ''}</div>
        <div>No lanzado por el Generador</div>
        {research.data.fresh_replay.yaml_binding === 'MISMATCH'
          ? <div>Bytes distintos a los validados — aprobación inválida</div>
          : <a href={`/api/generator/strategies/${strategyId}/research/export-manifest`} download>Descargar manifest</a>}
      </section>}
      {!showDetails && <button type="button" onClick={handleSave} disabled={!validIdentity || rejected || !!replay.phase || saving}>Guardar estrategia</button>}
      {rejected && <div>Replay rechazado: no se puede guardar.</div>}
      </aside>
      {showDetails && <div className="candidate-detail-right">
        <section className="gen-detail-card" aria-label="Comparación de evidencia">
          <h3>Métricas</h3>
          <table aria-label="Comparación de métricas" style={{ width: '100%', fontSize: 11, textAlign: 'left' }}>
            <thead><tr><th>Indicador</th><th>Cribado aprox.</th><th>Replay acotado</th><th>Replay holdout</th></tr></thead>
            <tbody>{[
              ['Profit factor', metrics.profit_factor, replayMetrics?.profit_factor],
              ['Win rate', metrics.win_rate, replayMetrics?.win_rate],
              ['Drawdown máximo', metrics.max_drawdown_pct, replayMetrics?.max_drawdown_pct],
              ['Operaciones', metrics.total_trades, candidate?.replay_trades],
              ['Beneficio neto', metrics.net_profit ?? metrics.total_pnl_usd, replayMetrics?.net_profit],
              ['PF ajustado por costes', null, replayMetrics?.profit_factor_haircut],
            ].map(([label, screening, bounded]) => <tr key={String(label)}><th>{label}</th><td>{screening == null ? 'Sin datos' : formatNumber(screening as number, 2)}</td><td>{bounded == null ? 'Sin datos' : formatNumber(bounded as number, 2)}</td><td>Sin datos</td></tr>)}</tbody>
          </table>
          <div>Cribado aprox. · no es aprobación financiera.<HelpPopover label="Ayuda: Métricas del Cribado">Métricas del Cribado aproximadas; no constituyen aprobación financiera.</HelpPopover></div>
        </section>
        <section className="gen-detail-card" aria-label="Curva de equity aprox. (Cribado)">
          <h3>Curva de equity · aprox. (Cribado)</h3>
          <EquityCurveChart curve={(Array.isArray(detail.equity_curve_json) ? detail.equity_curve_json : Array.isArray(metrics.equity_curve) ? metrics.equity_curve : []).filter((point: any) => point?.timestamp != null && point?.equity != null).map((point: any) => [point.timestamp, point.equity])} />
        </section>
        <details><summary>Razonamiento y detalle</summary><LLMReasoningPanel screeningDetail onDownloadYaml={() => downloadYaml(strategyId, detail.strategy_name)} iteration={{ ...detail, strategy_id: undefined, metrics,
          initial_capital: detail.initial_capital ?? metrics.initial_capital,
          equity_curve_json: Array.isArray(detail.equity_curve_json) ? detail.equity_curve_json : metrics.equity_curve ?? [],
          exit_reasons_json: detail.exit_reasons_json ?? detail.exit_breakdown ?? metrics.exit_reasons_summary,
        }} /></details>
        <button type="button" className="gen-results-detail" onClick={() => setShowTrades(!showTrades)}>{showTrades ? 'Ocultar operaciones' : 'Ver operaciones'}</button>
        {showTrades && <section aria-label="Operaciones aprox. (Cribado)"><h3>Operaciones · aprox. (Cribado)</h3><StrategyTradesPanel strategyId={strategyId} strategyName={detail.strategy_name} onClose={() => setShowTrades(false)} /></section>}
      </div>}
      </div>
    </div>
  )
}

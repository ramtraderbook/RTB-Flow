import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { useGeneratorStore } from '../../hooks/useGenerator'
import { getReplayValidationState, subscribeReplayValidation } from '../../utils/replayValidationStore'
import LLMReasoningPanel from './LLMReasoningPanel'
import ReplayApprovalPanel from './ReplayApprovalPanel'
import SearchRiskCard from './SearchRiskCard'

/** Load the persisted strategy, never the currently selected run's config. */
export default function CandidateDetailPanel({ strategyId, showDetails = true }: { strategyId: number | string; showDetails?: boolean }) {
  const [detail, setDetail] = useState<any>(null)
  const [error, setError] = useState('')
  const [risk, setRisk] = useState<Parameters<typeof SearchRiskCard>[0]['risk'] | null>(null)
  const [research, setResearch] = useState<{ id: string; data: any } | null>(null)
  const [saving, setSaving] = useState(false)
  const saveLock = useRef(false)
  const saveStrategy = useGeneratorStore((s) => s.saveStrategy)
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

  if (error) return <div role="alert">{error}</div>
  if (!detail) return <div role="status">Cargando detalle…</div>
  const object = (value: any): Record<string, any> => value && typeof value === 'object' && !Array.isArray(value) ? value : {}
  const fitness = object(detail.fitness_json)
  const metrics = { ...fitness, ...object(detail.metrics), ...object(fitness.metrics) }
  const approval = replay.approval ?? fitness.replay_approval
  const rejected = approval?.verdict === 'REJECTED'
  const validIdentity = String(detail.id) === String(strategyId) && !!detail.run_id
  const handleSave = async () => {
    if (!validIdentity || rejected || replay.phase || saveLock.current) return
    saveLock.current = true
    setSaving(true)
    try { await saveStrategy(strategyId, detail.strategy_name) } finally { saveLock.current = false; setSaving(false) }
  }
  return (
    <div>
      {!validIdentity && <div role="alert">Identidad o run de la estrategia no disponible.</div>}
      <ReplayApprovalPanel strategyId={validIdentity ? strategyId : null} runId={validIdentity ? detail.run_id : null} initialApproval={approval} />
      {risk ? <SearchRiskCard risk={risk} /> : <div>Riesgo de búsqueda: sin evidencia disponible.</div>}
      {research?.id === String(strategyId) && <section aria-label="Registro de investigación">
        <h3>Registro de investigación</h3>
        <div>Hipótesis: {research.data.hypothesis_id ?? 'UNKNOWN'}</div>
        <div>Arquetipo: {research.data.research.archetype ?? 'UNKNOWN'}</div>
        <div>Fingerprint: {research.data.research.thesis_fingerprint ?? 'UNKNOWN'}</div>
        <div>SHA-256 raw: {research.data.yaml.raw_sha256 ?? 'UNKNOWN'}</div>
        <div>SHA-256 canónico: {research.data.yaml.canonical_sha256 ?? 'UNKNOWN'}</div>
        <div>Cribado: {research.data.screening.result_class ?? 'UNKNOWN'} · {research.data.screening.eligibility ?? 'unknown'}</div>
        <div>Replay: {research.data.fresh_replay.result_class ?? 'UNKNOWN'} · {research.data.fresh_replay.approval ?? 'MISSING'}</div>
        <div>Vínculo YAML: {research.data.fresh_replay.yaml_binding ?? 'UNVERIFIED'}{research.data.fresh_replay.yaml_binding !== 'VERIFIED' ? ' · no verificado' : ''}</div>
        <div>No lanzado por el Generador</div>
        {research.data.fresh_replay.yaml_binding === 'MISMATCH'
          ? <div>Bytes distintos a los validados — aprobación inválida</div>
          : <a href={`/api/generator/strategies/${strategyId}/research/export-manifest`} download>Descargar manifest</a>}
      </section>}
      <button type="button" onClick={handleSave} disabled={!validIdentity || rejected || !!replay.phase || saving}>Guardar estrategia</button>
      {rejected && <div>Replay rechazado: no se puede guardar.</div>}
      {showDetails && <>
        <div>Métricas del Cribado aproximadas; no constituyen aprobación financiera.</div>
        <LLMReasoningPanel iteration={{ ...detail, strategy_id: undefined, metrics,
          initial_capital: detail.initial_capital ?? metrics.initial_capital,
          equity_curve_json: Array.isArray(detail.equity_curve_json) ? detail.equity_curve_json : metrics.equity_curve ?? [],
          exit_reasons_json: detail.exit_reasons_json ?? detail.exit_breakdown ?? metrics.exit_reasons_summary,
        }} />
      </>}
    </div>
  )
}

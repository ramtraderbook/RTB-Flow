import { useEffect, useState } from 'react'
import { formatNumber } from '../../utils/format'

type Stats = { mean: number | null; p50: number | null; p90: number | null }
type QualityReport = {
  funnel: Record<string, number | 'not_applicable'>
  rejections: { by_rejection_layer: Record<string, number> }
  cost_latency: { per_parsed_candidate: { cost_usd: Stats; latency_ms: Stats } }
  diversity: { distinct_thesis_fingerprints: number; exact_duplicates: number }
  authority: { SCREENING: number; VALIDATED: number; UNKNOWN: number; APPROVED?: number; REJECTED?: number; BINDING_UNVERIFIED?: number }
}

const formatCount = (value: number | undefined) => formatNumber(value, 0)
const stages = [ ['planned', 'Plan'], ['parsed', 'Parseo'], ['schema_ok', 'Schema'], ['semantic_ok', 'Semántica'], ['critic_ok', 'Crítico'], ['cribado_eligible', 'Elegible Cribado'], ['replay_observed', 'Replay observado (no es aprobación)'] ] as const

export default function LLMQualityPanel({ runId }: { runId: string }) {
  const [result, setResult] = useState<{ runId: string; report: QualityReport } | null>(null)
  const url = `/api/generator/llm/runs/${encodeURIComponent(runId)}/quality`

  useEffect(() => {
    let active = true
    let token = 0
    setResult(null)
    const refresh = () => {
      const request = ++token
      fetch(url)
        .then(async response => response.ok ? response.json() : null)
        .then(report => { if (active && token === request) setResult(report ? { runId, report } : null) })
        .catch(() => { if (active && token === request) setResult(null) })
    }
    refresh()
    const interval = setInterval(refresh, 10000)
    return () => { active = false; clearInterval(interval) }
  }, [runId, url])

  if (!result || result.runId !== runId || !result.report.funnel || !result.report.rejections?.by_rejection_layer || !result.report.cost_latency?.per_parsed_candidate?.cost_usd || !result.report.cost_latency?.per_parsed_candidate?.latency_ms || !result.report.diversity || !result.report.authority) return null
  const { funnel, rejections, cost_latency, diversity, authority } = result.report
  return (
    <details style={{ border: '1px solid #1e293b', borderRadius: 6, padding: 12, color: '#e2e8f0', background: '#0d1117' }}>
      <summary>Calidad del generador</summary>
      <h4>Embudo</h4>
      {stages.map(([stage, label]) => <div key={stage}>{label} → {funnel[stage] === 'not_applicable' ? 'No aplica' : formatCount(funnel[stage])}</div>)}
      <div>Crítico no disponible: {funnel.critic_unavailable === 'not_applicable' ? 'No aplica' : formatCount(funnel.critic_unavailable)}</div>
      <h4>Rechazos por capa</h4>
      {Object.entries(rejections.by_rejection_layer).map(([layer, count]) => <div key={layer}>{layer}: {formatCount(count)}</div>)}
      <h4>Costo y latencia por candidato parseado (schema válido si aplica)</h4>
      {([['Costo (USD)', cost_latency.per_parsed_candidate.cost_usd, 4], ['Latencia (ms)', cost_latency.per_parsed_candidate.latency_ms, 0]] as const).map(([label, stats, decimals]) => (
        <div key={label}>{label}: media {formatNumber(stats.mean, decimals)} · p50 {formatNumber(stats.p50, decimals)} · p90 {formatNumber(stats.p90, decimals)}</div>
      ))}
      <h4>Diversidad de tesis</h4>
      <div>Fingerprints distintos: {formatCount(diversity.distinct_thesis_fingerprints)} · Duplicados exactos: {formatCount(diversity.exact_duplicates)}</div>
      <h4>Autoridad</h4>
      <div>SCREENING: {formatCount(authority.SCREENING)} · UNKNOWN: {formatCount(authority.UNKNOWN)}</div>
      <div>Replay ejecutado (VALIDATED): {formatCount(authority.VALIDATED)}</div>
      <div>Aprobado por filtros con binding verificado: {formatCount(authority.APPROVED)}</div>
      <div>Rechazado por filtros: {formatCount(authority.REJECTED)}</div>
      <div>Binding no verificado / inválido: {formatCount(authority.BINDING_UNVERIFIED)}</div>
      <p>SCREENING y Replay ejecutado no implican aprobación. Los rechazos requieren binding verificado; los bindings no verificados corresponden a Replay ejecutados.</p>
      <a href={`${url}.md`} download>Descargar Markdown</a>
    </details>
  )
}

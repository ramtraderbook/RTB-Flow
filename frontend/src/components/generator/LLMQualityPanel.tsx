import { useEffect, useState } from 'react'

type Stats = { mean: number | null; p50: number | null; p90: number | null }
type QualityReport = {
  funnel: Record<string, number | 'not_applicable'>
  rejections: { by_rejection_layer: Record<string, number> }
  cost_latency: { cost_usd: Stats; latency_ms: Stats }
  diversity: { distinct_thesis_fingerprints: number; exact_duplicates: number }
  authority: { SCREENING: number; VALIDATED: number; UNKNOWN: number; APPROVED?: number; REJECTED?: number; BINDING_UNVERIFIED?: number }
}

const formatNumber = (value: number | null) => value == null ? '—' : new Intl.NumberFormat('es-AR', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value)
const formatCount = (value: number | undefined) => value == null ? '—' : new Intl.NumberFormat('es-AR').format(value)

export default function LLMQualityPanel({ runId }: { runId: string }) {
  const [result, setResult] = useState<{ runId: string; report: QualityReport } | null>(null)
  const url = `/api/generator/llm/runs/${encodeURIComponent(runId)}/quality`

  useEffect(() => {
    let active = true
    setResult(null)
    fetch(url)
      .then(async response => response.ok ? response.json() : null)
      .then(report => { if (active && report) setResult({ runId, report }) })
      .catch(() => { if (active) setResult(null) })
    return () => { active = false }
  }, [runId, url])

  if (!result || result.runId !== runId || !result.report.funnel || !result.report.rejections?.by_rejection_layer || !result.report.cost_latency?.cost_usd || !result.report.cost_latency?.latency_ms || !result.report.diversity || !result.report.authority) return null
  const { funnel, rejections, cost_latency, diversity, authority } = result.report
  return (
    <details style={{ border: '1px solid #1e293b', borderRadius: 6, padding: 12, color: '#e2e8f0', background: '#0d1117' }}>
      <summary>Calidad del generador</summary>
      <h4>Embudo</h4>
      {Object.entries(funnel).map(([stage, count]) => <div key={stage}>{stage === 'replay_observed' ? 'Replay observado (no es aprobación)' : stage} → {count === 'not_applicable' ? 'No aplica' : formatCount(count)}</div>)}
      <h4>Rechazos por capa</h4>
      {Object.entries(rejections.by_rejection_layer).map(([layer, count]) => <div key={layer}>{layer}: {formatCount(count)}</div>)}
      <h4>Costo y latencia por candidato estructuralmente válido</h4>
      {([['Costo (USD)', cost_latency.cost_usd], ['Latencia (ms)', cost_latency.latency_ms]] as const).map(([label, stats]) => (
        <div key={label}>{label}: media {formatNumber(stats.mean)} · p50 {formatNumber(stats.p50)} · p90 {formatNumber(stats.p90)}</div>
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

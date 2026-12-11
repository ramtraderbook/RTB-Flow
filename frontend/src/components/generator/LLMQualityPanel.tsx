import { useEffect, useRef, useState } from 'react'
import { formatNumber } from '../../utils/format'
import { fetchCapabilities } from '../../utils/runCapabilities'

type Stats = { mean: number | null; p50: number | null; p90: number | null }
type AllAttempts = { attempts?: number; cost_unknown_attempts?: number; total_cost_usd?: number; cost_usd?: Stats; latency_ms?: Stats }
type QualityReport = {
  funnel?: Record<string, unknown>
  rejections?: { by_rejection_layer?: Record<string, unknown> }
  cost_latency?: { per_parsed_candidate?: { cost_usd?: Stats; latency_ms?: Stats }; all_attempts?: AllAttempts }
  diversity?: { distinct_thesis_fingerprints?: unknown; exact_duplicates?: unknown }
  authority?: Record<string, unknown>
}

const NO_DATA = 'Sin datos'
// Secciones ausentes, null o de otro tipo se tratan igual: evidencia faltante.
const asObject = <T extends object>(value: unknown): Partial<T> =>
  (value && typeof value === 'object' && !Array.isArray(value) ? (value as Partial<T>) : {})
const isNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
// Evidencia ausente o corrupta se muestra como faltante, nunca como cero.
const formatCount = (value: unknown) => (isNumber(value) ? formatNumber(value, 0) : NO_DATA)
const formatStage = (value: unknown) => (value === 'not_applicable' ? 'No aplica' : formatCount(value))
const formatStat = (value: unknown, decimals: number) => (value === null || isNumber(value) ? formatNumber(value as number | null, decimals) : NO_DATA)
const USD_DECIMALS = 3
// Mismo compacto que .gen-quality-card h4: el nivel correcto es h3 bajo el h2 de la pestaña.
const compactCardHeading = { margin: '0 0 4px', fontSize: 14, lineHeight: 1.3 }
const REJECTION_STAGES: Record<string, string> = {
  llm_response: 'Respuesta LLM', parse: 'Parseo', validation: 'Validación',
  duplicate: 'Duplicado', backtest: 'Backtest', screening: 'Cribado',
}
// Orden y nombres del embudo del plan (5.7.2): plan → parseo → validador → crítico → Cribado → Replay.
const stages = [
  ['planned', 'Plan creado'], ['parsed', 'YAML parseado'], ['schema_ok', 'Schema válido'],
  ['semantic_ok', 'Validador semántico'], ['critic_ok', 'Crítico sin errores'],
  ['cribado_eligible', 'Elegible Cribado'], ['replay_observed', 'Replay observado (no es aprobación)'],
] as const

type Comparison = {
  a?: { run_id?: string; report?: QualityReport }
  b?: { run_id?: string; report?: QualityReport }
  corpus?: { comparable?: boolean | 'unknown' | 'catalog_drift'; differences?: string[]; missing?: string[]; catalog_drift_fraction?: number | null; catalog_type_changes?: number;
    catalog_drift?: Record<string, { only_a_count: number; only_b_count: number; shared_count: number; only_a: string[]; only_b: string[] }> | null }
  generation?: { differences?: string[]; fields?: Record<string, { a: unknown; b: unknown }>; prompt_template_version?: string; system_prompt_identity?: { a?: unknown; b?: unknown; equal?: boolean | null } }
}
const show = (value: unknown) => {
  if (Array.isArray(value)) return value.join(', ') || '∅'
  if (value === null || value === undefined) return '∅'
  if (isNumber(value)) return formatNumber(value, Number.isInteger(value) ? 0 : 2)
  return String(value)
}

function verdict(corpus: Comparison['corpus']) {
  if (corpus?.comparable === true) return 'Mismo corpus: comparable'
  if (corpus?.comparable === 'catalog_drift') {
    const fraction = corpus.catalog_drift_fraction
    // Una deriva no nula nunca se muestra como 0,0 %.
    const pct = !isNumber(fraction) ? '?' : fraction > 0 && fraction < 0.001 ? '< 0,1' : formatNumber(fraction * 100, 1)
    const types = isNumber(corpus.catalog_type_changes) && corpus.catalog_type_changes > 0
      ? ` y ${formatCount(corpus.catalog_type_changes)} tipos inferidos del valor actual` : ''
    return `Mismo corpus salvo deriva del catálogo en vivo (claves dinámicas: ${pct} % de indicadores${types}): comparable con esa salvedad`
  }
  if (corpus?.comparable === false) return `Corpus distinto: no comparable (difiere: ${(corpus.differences ?? []).join(', ')})`
  return `Corpus desconocido: no se puede afirmar que sea el mismo (falta: ${(corpus?.missing ?? []).join(', ')})`
}

const compareError = (status: number | null) => {
  if (status === 422) return 'Elegí un run distinto del actual.'
  if (status === 404) return 'No se puede comparar: el otro run no existe o no tiene el reporte de calidad activado.'
  return 'No se pudo comparar (error del servidor o de red). Reintentá.'
}

function CompareRuns({ runId, url }: { runId: string; url: string }) {
  const [other, setOther] = useState('')
  const [state, setState] = useState<{ runId: string; target: string; comparison?: Comparison; error?: string; pending?: boolean } | null>(null)
  const sequence = useRef(0)
  useEffect(() => { sequence.current += 1; setState(null); setOther('') }, [runId])
  const submit = (event?: { preventDefault: () => void }) => {
    event?.preventDefault()
    const target = other.trim()
    if (!target) return
    // Sólo la última comparación pedida puede mostrarse.
    const request = ++sequence.current
    setState({ runId, target, pending: true })
    fetch(`${url}/compare/${encodeURIComponent(target)}`)
      .then(async response => {
        if (!response.ok) throw Object.assign(new Error('compare failed'), { status: response.status })
        return response.json()
      })
      .then(comparison => { if (sequence.current === request) setState({ runId, target, comparison }) })
      .catch(error => { if (sequence.current === request) setState({ runId, target, error: compareError(typeof error?.status === 'number' ? error.status : null) }) })
  }
  const onChange = (value: string) => {
    // Editar el run invalida el resultado anterior y cualquier respuesta en vuelo.
    sequence.current += 1
    setOther(value)
    setState(null)
  }
  const current = state && state.runId === runId ? state : null
  const comparison = current?.comparison
  const funnelA = asObject<Record<string, unknown>>(comparison?.a?.report?.funnel) as Record<string, unknown>
  const funnelB = asObject<Record<string, unknown>>(comparison?.b?.report?.funnel) as Record<string, unknown>
  const fields = comparison?.generation?.fields ?? {}
  return (
    <form onSubmit={submit}>
      <h3 style={compactCardHeading}>Comparar con otro run</h3>
      <label>Run a comparar <input value={other} onChange={event => onChange(event.target.value)} /></label>
      <button type="submit" disabled={Boolean(current?.pending)}>Comparar</button>
      {current?.pending && <p role="status">Comparando…</p>}
      {current?.error && <p role="alert">{current.error}</p>}
      {comparison && (
        <div role="status">
          <div>Comparado con: {show(comparison.b?.run_id ?? current?.target)}</div>
          <div>{verdict(comparison.corpus)}</div>
          {Object.entries(comparison.corpus?.catalog_drift ?? {}).map(([module, drift]) => (
            <div key={module}>
              Catálogo {module}: {formatCount(drift.shared_count)} compartidos, {formatCount(drift.only_a_count)} sólo en este run, {formatCount(drift.only_b_count)} sólo en el otro
              {(drift.only_a.length > 0 || drift.only_b.length > 0) && <> ({[...drift.only_a, ...drift.only_b].slice(0, 6).join(', ')}{drift.only_a_count + drift.only_b_count > 6 ? '…' : ''})</>}
              {' '}— el catálogo sale del registry en vivo; claves dinámicas pueden aparecer o desaparecer entre runs.
            </div>
          ))}
          {(comparison.generation?.differences ?? []).map(key => <div key={key}>{key}: {show(fields[key]?.a)} → {show(fields[key]?.b)}</div>)}
          {comparison.corpus?.comparable === true || comparison.corpus?.comparable === 'catalog_drift'
            ? stages.map(([stage, label]) => <div key={stage}>{label}: {formatStage(funnelA[stage])} → {formatStage(funnelB[stage])}</div>)
            : <div>El embudo no se compara entre corpus distintos o desconocidos.</div>}
          <div>Versión de plantilla de prompt: {comparison.generation?.system_prompt_identity
            ? `${show(comparison.generation.system_prompt_identity.a)} → ${show(comparison.generation.system_prompt_identity.b)}`
            : comparison.generation?.prompt_template_version && comparison.generation.prompt_template_version !== 'unknown'
              ? comparison.generation.prompt_template_version : 'desconocida'}</div>
          <p>Comparación descriptiva, no financiera: no ordena ni aprueba estrategias.</p>
        </div>
      )}
    </form>
  )
}

function StatsLine({ label, stats, decimals }: { label: string; stats: Stats | undefined; decimals: number }) {
  if (!stats || typeof stats !== 'object') return <div>{label}: {NO_DATA}</div>
  return <div>{label}: media {formatStat(stats.mean, decimals)} · p50 {formatStat(stats.p50, decimals)} · p90 {formatStat(stats.p90, decimals)}</div>
}

/** Monta el panel sólo si el run lo tiene activado, sin pedir un /quality que daría 404. */
export function QualityPanelGate({ runId }: { runId: string }) {
  const [state, setState] = useState<{ runId: string; show: boolean; milestone: boolean | null } | null>(null)
  useEffect(() => {
    let active = true
    setState(null)
    fetchCapabilities(runId).then(caps => {
      // Sin capabilities (backend viejo) se conserva el comportamiento anterior.
      if (active) setState({ runId, show: caps === null ? true : caps.quality_dashboard, milestone: caps ? caps.milestone : null })
    })
    return () => { active = false }
  }, [runId])
  if (!state || state.runId !== runId) return null
  if (!state.show) {
    const lane = state.milestone === true ? 'milestone' : state.milestone === false ? 'clásico' : null
    return <section aria-label="Calidad del generador" className="gen-quality-card"><p>{lane ? `Carril ${lane}: ` : ''}sin cobertura de calidad registrada. No es un cero.</p></section>
  }
  return <>
    {state.milestone === true && <p>Carril milestone.</p>}
    {state.milestone === false && <p>Carril clásico.</p>}
    <LLMQualityPanel runId={runId} />
  </>
}

export default function LLMQualityPanel({ runId }: { runId: string }) {
  const [result, setResult] = useState<{ runId: string; report: QualityReport; stale: boolean } | null>(null)
  const url = `/api/generator/llm/runs/${encodeURIComponent(runId)}/quality`

  useEffect(() => {
    let active = true
    let token = 0
    setResult(null)
    const refresh = () => {
      const request = ++token
      const current = () => active && token === request
      // Un refresco fallido (red o 5xx) conserva el último reporte del mismo run y lo avisa.
      // Un 404 es definitivo (run borrado o dashboard deshabilitado): se oculta el panel.
      const failed = () => { if (current()) setResult(prev => (prev && prev.runId === runId ? { ...prev, stale: true } : null)) }
      fetch(url)
        .then(async response => {
          if (response.status === 404) {
            // Definitivo (flag OFF, run histórico o borrado): dejar de consultar este run.
            clearInterval(interval)
            if (current()) setResult(null)
            return undefined
          }
          return response.ok ? response.json() : null
        })
        .then(report => {
          if (!current() || report === undefined) return
          if (report && typeof report === 'object' && !Array.isArray(report)) setResult({ runId, report, stale: false })
          else failed()
        })
        .catch(failed)
    }
    refresh()
    const interval = setInterval(refresh, 10000)
    return () => { active = false; clearInterval(interval) }
  }, [runId, url])

  if (!result || result.runId !== runId) return null
  const report = result.report
  const funnel = asObject<Record<string, unknown>>(report.funnel) as Record<string, unknown>
  const authority = asObject<Record<string, unknown>>(report.authority) as Record<string, unknown>
  const diversity = asObject<NonNullable<QualityReport['diversity']>>(report.diversity)
  const rawLayers = asObject<NonNullable<QualityReport['rejections']>>(report.rejections).by_rejection_layer
  const layers = rawLayers && typeof rawLayers === 'object' && !Array.isArray(rawLayers) ? rawLayers : null
  const costLatency = asObject<NonNullable<QualityReport['cost_latency']>>(report.cost_latency)
  const perCandidate = asObject<NonNullable<NonNullable<QualityReport['cost_latency']>['per_parsed_candidate']>>(costLatency.per_parsed_candidate)
  const allAttempts = costLatency.all_attempts && typeof costLatency.all_attempts === 'object' ? costLatency.all_attempts : null
  const unknownCost = isNumber(allAttempts?.cost_unknown_attempts) && allAttempts.cost_unknown_attempts > 0 ? allAttempts.cost_unknown_attempts : 0
  return (
    <details aria-label="Calidad del generador" className="gen-quality">
      {/* El aviso también va en el summary: un details cerrado no expone su contenido. */}
      <summary>Calidad del generador{result.stale ? ' (datos desactualizados)' : ''}</summary>
      {result.stale && <p role="status">No se pudo actualizar; se muestran los datos anteriores.</p>}
      <div className="gen-quality-grid"><section className="gen-quality-card"><h3 style={compactCardHeading}>Embudo de calidad</h3>
      <p>Conteos de etapas de calidad alcanzadas. No es el embudo de rechazos ni una fracción del total planificado.</p>
      {stages.map(([stage, label]) => <div key={stage} data-stage={stage}>{label} → {formatStage(funnel[stage])}</div>)}
      <div>Crítico no disponible: {formatStage(funnel.critic_unavailable)}</div>
      </section><section className="gen-quality-card"><h3 style={compactCardHeading}>Rechazos por capa</h3>
      <p>Embudo de rechazo, distinto del embudo de calidad. El denominador, cuando el archivo lo trae, es cuántas iteraciones entraron a esa etapa, no el total planificado.</p>
      {Array.isArray((report.rejections as { stages?: unknown } | undefined)?.stages) && (report.rejections as { stages: unknown[] }).stages.map((stage, index) => {
        const row = stage && typeof stage === 'object' ? stage as { stage?: unknown; entered?: unknown; rejected?: unknown } : {}
        const name = typeof row.stage === 'string' ? (REJECTION_STAGES[row.stage] ?? row.stage) : NO_DATA
        const entered = row.entered
        const rejected = row.rejected
        const key = typeof row.stage === 'string' ? row.stage : `stage-${index}`
        return <div key={key}>{isNumber(entered) && isNumber(rejected) ? `${name}: ${formatCount(rejected)} rechazadas de ${formatCount(entered)} que entraron` : `${name}: ${NO_DATA}`}</div>
      })}
      {layers ? Object.entries(layers).map(([layer, count]) => <div key={layer}>{layer}: {formatCount(count)}</div>) : <div>{NO_DATA}</div>}
      </section><section className="gen-quality-card"><h3 style={compactCardHeading}>Costo y latencia por candidato parseado (schema válido si aplica)</h3>
      <StatsLine label="Costo (USD)" stats={perCandidate.cost_usd} decimals={USD_DECIMALS} />
      <StatsLine label="Latencia (ms)" stats={perCandidate.latency_ms} decimals={0} />
      {allAttempts && (
        <div>Gasto total (todos los intentos, incluidos fallidos): {unknownCost ? 'al menos ' : ''}{isNumber(allAttempts.total_cost_usd) ? formatNumber(allAttempts.total_cost_usd, USD_DECIMALS) : NO_DATA} USD en {formatCount(allAttempts.attempts)} intentos{unknownCost ? ` (${formatCount(unknownCost)} sin costo registrado)` : ''}</div>
      )}
      </section><section className="gen-quality-card"><h3 style={compactCardHeading}>Diversidad de tesis</h3>
      <div>Fingerprints distintos: {formatCount(diversity.distinct_thesis_fingerprints)} · Duplicados exactos: {formatCount(diversity.exact_duplicates)}</div>
      </section><section className="gen-quality-card"><h3 style={compactCardHeading}>Autoridad</h3>
      <div>SCREENING: {formatCount(authority.SCREENING)} · UNKNOWN: {formatCount(authority.UNKNOWN)}</div>
      <div>Replay ejecutado (VALIDATED): {formatCount(authority.VALIDATED)}</div>
      <div>Aprobado por filtros con binding verificado: {formatCount(authority.APPROVED)}</div>
      <div>Rechazado por filtros: {formatCount(authority.REJECTED)}</div>
      <div>Binding no verificado / inválido: {formatCount(authority.BINDING_UNVERIFIED)}</div>
      <p>SCREENING y Replay ejecutado no implican aprobación. Los rechazos requieren binding verificado; los bindings no verificados corresponden a Replay ejecutados.</p>
      </section></div>
      <a href={`${url}.md`} download>Descargar Markdown</a>
      <section className="gen-quality-card"><CompareRuns runId={runId} url={url} /></section>
    </details>
  )
}

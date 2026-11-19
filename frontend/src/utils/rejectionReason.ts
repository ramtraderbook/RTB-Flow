/**
 * One-line explanation of why an LLM iteration was rejected, from stored evidence
 * only (rejection layer/details, Cribado screening evidence, fitness failures).
 * Returns '' when nothing explains it; never invents a reason.
 */
import { formatNumber } from './format'

const LAYER_LABELS: Record<string, string> = {
  provider: 'Proveedor', parse: 'Parse', schema: 'Schema tipado', config: 'Configuración', critic: 'Crítico causal', syntactic: 'Validación', archetype: 'Arquetipo',
  fire_rate: 'Frecuencia', cribado_gate: 'Gate Cribado', exit_policy: 'Política de salida',
  duplicate: 'Duplicada', same_thesis: 'Misma tesis',
}

function asObject(value: any): Record<string, any> | null {
  if (value && typeof value === 'object' && !Array.isArray(value)) return value
  if (typeof value !== 'string' || !value.trim()) return null
  try {
    const parsed = JSON.parse(value)
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : null
  } catch {
    return null
  }
}

function asList(value: any): any[] {
  if (Array.isArray(value)) return value
  if (typeof value !== 'string' || !value.trim()) return []
  try {
    const parsed = JSON.parse(value)
    return Array.isArray(parsed) ? parsed : [value]
  } catch {
    return [value]
  }
}

const num = (value: any) => (typeof value === 'number'
  ? formatNumber(value, Number.isInteger(value) ? 0 : 2) : String(value ?? '—'))

export function rejectionReason(iter: any): string {
  if (!iter || iter.outcome === 'pass') return ''
  const rawDetails = asObject(iter.rejection_details)
  const legacyNote = iter.rejection_layer === 'same_thesis' || rawDetails?.layer === 'same_thesis'
  const details = legacyNote ? null : rawDetails
  const summary = details ? String(details.summary || details.message || '').trim()
    : !legacyNote && typeof iter.rejection_details === 'string' ? iter.rejection_details.trim() : ''
  if (summary) {
    const layer = iter.rejection_layer || details?.layer
    return layer ? `${LAYER_LABELS[layer] || layer}: ${summary}` : summary
  }
  const evidence = asObject(asObject(iter.fitness_json)?.screening_evidence)
  const gate = evidence?.activity_gate
  if (gate?.verdict === 'rejected') {
    return `Actividad ${gate.rule || 'actividad'}: ${num(gate.observed)} (requerido ${num(gate.required)})`
  }
  const prefilter = evidence?.financial_prefilter
  if (prefilter?.verdict === 'rejected') {
    return `Prefiltro aprox.: ${asList(prefilter.failures)[0] || 'filtros financieros'}`
  }
  const failure = asList(iter.filter_failures)[0] ?? asList(iter.fitness_failures)[0]
  return failure ? String(failure) : ''
}

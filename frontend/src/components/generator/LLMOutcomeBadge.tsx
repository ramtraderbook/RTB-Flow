// ── Outcome metadata ──────────────────────────────────────────────────────────

const OUTCOME_META: Record<string, any> = {
  pass:          { bg: '#0a2a20', border: '#22c55e', fg: '#22c55e', label: 'PASS', title: 'Pasó Cribado aproximado; no implica aprobación ni rentabilidad.' },
  fail_fitness:  { bg: '#2a1f0a', border: '#fbbf24', fg: '#fbbf24', label: 'FAIL FIT', title: 'Backtest ejecutó, pero no pasó filtros de fitness: PF, WR, trades, DD, etc.' },
  near_miss:     { bg: '#1a2a1a', border: '#86efac', fg: '#86efac', label: 'NEAR MISS', title: 'Casi pasa: falló pocos filtros de fitness. Vale la pena revisar.' },
  fail_backtest: { bg: '#2a0a0a', border: '#f87171', fg: '#f87171', label: 'FAIL BT', title: 'Falló la ejecución del backtest: datos, loader, replay o error runtime.' },
  fail_provider: { bg: '#2a0a0a', border: '#fb7185', fg: '#fb7185', label: 'FAIL LLM', title: 'Falló el provider/modelo LLM: HTTP 5xx, timeout, conexión o rate limit. No hubo YAML ni backtest.' },
  fail_parse:    { bg: '#2a0a0a', border: '#f87171', fg: '#f87171', label: 'FAIL PARSE', title: 'Respuesta LLM inválida: no se pudo extraer/parsear el YAML.' },
  fail_validate: { bg: '#2a1500', border: '#fb923c', fg: '#fb923c', label: 'FAIL VALID', title: 'YAML parseó, pero violó reglas semánticas/sintácticas: R01, RA01, fire-rate, indicador inválido, etc.' },
  skipped:       { bg: '#1f1f1f', border: '#6b7280', fg: '#9ca3af', label: 'SKIPPED', title: 'Iteración omitida; normalmente dry-run o control interno.' },
  duplicate:     { bg: '#1f1f1f', border: '#a78bfa', fg: '#c4b5fd', label: 'DUPLICADA', title: 'Repite una estrategia ya evaluada en la misma ventana, con los mismos costos y filtros.' },
  // Estados provisionales / en curso — persisted por upsert_llm_iteration_early
  backtesting:   { bg: '#0a1a2a', border: '#3b82f6', fg: '#60a5fa', label: 'BT RUN', title: 'Backtest en ejecución para esta iteración.' },
  in_progress:   { bg: '#0a1a2a', border: '#3b82f6', fg: '#60a5fa', label: 'RUNNING', title: 'Iteración en progreso.' },
  prompting:     { bg: '#0a1a2a', border: '#6366f1', fg: '#a5b4fc', label: 'PROMPTING', title: 'Generando estrategia con el LLM.' },
  validating:    { bg: '#1a1a0a', border: '#a78bfa', fg: '#c4b5fd', label: 'VALIDATING', title: 'Validando YAML, reglas semánticas y arquetipo.' },
}

function parseMaybeArray(value: any): any[] {
  if (Array.isArray(value)) return value
  if (typeof value !== 'string' || !value.trim()) return []
  try {
    const parsed = JSON.parse(value)
    return Array.isArray(parsed) ? parsed : []
  } catch {
    return [value]
  }
}

function firstRejectionSummary(iter: any) {
  const raw = iter?.rejection_details
  // The iterations API deserializes rejection_details into an object.
  if (raw && typeof raw === 'object') return String(raw.summary || raw.message || '').trim()
  if (typeof raw !== 'string' || !raw.trim()) return ''
  try {
    const parsed = JSON.parse(raw)
    return String(parsed.summary || parsed.message || '').trim()
  } catch {
    return raw.trim()
  }
}

function buildTooltip(meta: any, iter: any, failures: any[]) {
  const parts = [meta.title]
  const rejection = firstRejectionSummary(iter)
  const firstFailure = failures[0]
  if (rejection) parts.push(`Detalle: ${rejection}`)
  else if (firstFailure) parts.push(`Primer filtro: ${firstFailure}`)
  return parts.filter(Boolean).join('\n')
}

/**
 * Infiere el outcome para runs antiguos que no tienen la columna outcome persisted.
 * Solo se usa cuando outcome es null/undefined.
 */
function inferOutcome(iter: any) {
  const { fitness_score, passes_filters, filter_failures, total_trades } = iter
  if (passes_filters === 1 || passes_filters === true) return 'pass'
  if (fitness_score != null) return 'fail_fitness'
  const failures = Array.isArray(filter_failures) ? filter_failures : []
  if (total_trades == null && failures.length > 0) return 'fail_validate'
  return 'fail_parse'
}

/**
 * Near-miss: fail_fitness con solo 1 filtro fallando.
 * Estas estrategias están "a un paso" de pasar — valiosas para ajustar targets.
 */
function isNearMiss(iter: any, outcome: any) {
  if (outcome !== 'fail_fitness') return false
  const failures = parseMaybeArray(iter?.filter_failures)
  return failures.length === 1
}

// ── Component ──────────────────────────────────────────────────────────────────

export default function LLMOutcomeBadge({ outcome, iter }: { outcome?: any; iter?: any }) {
  const resolved = outcome || (iter ? inferOutcome(iter) : 'skipped')

  // Near-miss override: fail_fitness con exactamente 1 filtro fallando
  const nearMiss = isNearMiss(iter, resolved)
  const displayOutcome = nearMiss ? 'near_miss' : resolved

  const meta = OUTCOME_META[displayOutcome] || OUTCOME_META.skipped
  const failures = parseMaybeArray(iter?.filter_failures)
  const tooltip = buildTooltip(meta, iter, failures)

  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
      <span style={{
        display: 'inline-block',
        padding: '2px 7px',
        borderRadius: 3,
        fontSize: 11,
        fontWeight: 'bold',
        letterSpacing: '0.04em',
        background: meta.bg,
        border: `1px solid ${meta.border}`,
        color: meta.fg,
        fontFamily: 'monospace',
        cursor: 'help',
      }} title={tooltip}>
        {meta.label}
      </span>
      {nearMiss && failures.length > 0 && (
        <span style={{
          fontSize: 11,
          color: '#86efac',
          fontFamily: 'monospace',
          opacity: 0.8,
          maxWidth: 120,
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
        }}
          title={failures[0]}
        >
          {failures[0]}
        </span>
      )}
    </span>
  )
}

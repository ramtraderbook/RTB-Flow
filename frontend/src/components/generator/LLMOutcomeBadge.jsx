// ── Outcome metadata ──────────────────────────────────────────────────────────

const OUTCOME_META = {
  pass:          { bg: '#0a2a20', border: '#22c55e', fg: '#22c55e', label: 'PASS' },
  fail_fitness:  { bg: '#2a1f0a', border: '#fbbf24', fg: '#fbbf24', label: 'FAIL FIT' },
  near_miss:     { bg: '#1a2a1a', border: '#86efac', fg: '#86efac', label: 'NEAR MISS' },
  fail_backtest: { bg: '#2a0a0a', border: '#f87171', fg: '#f87171', label: 'FAIL BT' },
  fail_parse:    { bg: '#2a0a0a', border: '#f87171', fg: '#f87171', label: 'FAIL PARSE' },
  fail_validate: { bg: '#2a1500', border: '#fb923c', fg: '#fb923c', label: 'FAIL VALID' },
  skipped:       { bg: '#1f1f1f', border: '#6b7280', fg: '#9ca3af', label: 'SKIPPED' },
  // Estados provisionales / en curso — persisted por upsert_llm_iteration_early
  backtesting:   { bg: '#0a1a2a', border: '#3b82f6', fg: '#60a5fa', label: 'BT RUN' },
  in_progress:   { bg: '#0a1a2a', border: '#3b82f6', fg: '#60a5fa', label: 'RUNNING' },
  prompting:     { bg: '#0a1a2a', border: '#6366f1', fg: '#a5b4fc', label: 'PROMPTING' },
  validating:    { bg: '#1a1a0a', border: '#a78bfa', fg: '#c4b5fd', label: 'VALIDATING' },
}

/**
 * Infiere el outcome para runs antiguos que no tienen la columna outcome persisted.
 * Solo se usa cuando outcome es null/undefined.
 */
function inferOutcome(iter) {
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
function isNearMiss(iter, outcome) {
  if (outcome !== 'fail_fitness') return false
  const failures = Array.isArray(iter?.filter_failures) ? iter.filter_failures : []
  return failures.length === 1
}

// ── Component ──────────────────────────────────────────────────────────────────

export default function LLMOutcomeBadge({ outcome, iter }) {
  const resolved = outcome || (iter ? inferOutcome(iter) : 'skipped')

  // Near-miss override: fail_fitness con exactamente 1 filtro fallando
  const nearMiss = isNearMiss(iter, resolved)
  const displayOutcome = nearMiss ? 'near_miss' : resolved

  const meta = OUTCOME_META[displayOutcome] || OUTCOME_META.skipped
  const failures = Array.isArray(iter?.filter_failures) ? iter.filter_failures : []

  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
      <span style={{
        display: 'inline-block',
        padding: '2px 7px',
        borderRadius: 3,
        fontSize: 10,
        fontWeight: 'bold',
        letterSpacing: '0.04em',
        background: meta.bg,
        border: `1px solid ${meta.border}`,
        color: meta.fg,
        fontFamily: 'monospace',
      }}>
        {meta.label}
      </span>
      {nearMiss && failures.length > 0 && (
        <span style={{
          fontSize: 9,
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
// ── Outcome metadata ──────────────────────────────────────────────────────────

const OUTCOME_META = {
  pass:          { bg: '#0a2a20', border: '#22c55e', fg: '#22c55e', label: 'PASS' },
  fail_fitness:  { bg: '#2a1f0a', border: '#fbbf24', fg: '#fbbf24', label: 'FAIL FIT' },
  fail_backtest: { bg: '#2a0a0a', border: '#f87171', fg: '#f87171', label: 'FAIL BT' },
  fail_parse:    { bg: '#2a0a0a', border: '#f87171', fg: '#f87171', label: 'FAIL PARSE' },
  fail_validate: { bg: '#2a1500', border: '#fb923c', fg: '#fb923c', label: 'FAIL VALID' },
  skipped:       { bg: '#1f1f1f', border: '#6b7280', fg: '#9ca3af', label: 'SKIPPED' },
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

// ── Component ──────────────────────────────────────────────────────────────────

export default function LLMOutcomeBadge({ outcome, iter }) {
  const resolved = outcome || (iter ? inferOutcome(iter) : 'skipped')
  const meta = OUTCOME_META[resolved] || OUTCOME_META.skipped
  return (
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
  )
}
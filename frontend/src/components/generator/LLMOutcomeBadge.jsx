import { formatNumber } from '../../utils/format'

// ── Outcome metadata ──────────────────────────────────────────────────────────

const OUTCOME_META = {
  pass:          { bg: '#0a2a20', border: '#22c55e', fg: '#22c55e', label: 'PASS' },
  fail_fitness:  { bg: '#2a1f0a', border: '#fbbf24', fg: '#fbbf24', label: 'FAIL FITNESS' },
  fail_backtest: { bg: '#2a0a0a', border: '#f87171', fg: '#f87171', label: 'FAIL BACKTEST' },
  fail_parse:    { bg: '#2a0a0a', border: '#f87171', fg: '#f87171', label: 'FAIL PARSE' },
  fail_validate: { bg: '#2a0a0a', border: '#f87171', fg: '#f87171', label: 'FAIL VALIDATE' },
  skipped:       { bg: '#1f1f1f', border: '#6b7280', fg: '#9ca3af', label: 'SKIPPED' },
}

// ── Component ──────────────────────────────────────────────────────────────────

export default function LLMOutcomeBadge({ outcome }) {
  const meta = OUTCOME_META[outcome] || OUTCOME_META.skipped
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
import { formatNumber } from '../../utils/format'

// ── Stop reason metadata ───────────────────────────────────────────────────────

const STOP_REASON_META = {
  target_reached:   { color: '#22c55e', label: 'Target alcanzado' },
  max_iterations:   { color: '#3b82f6', label: 'Max iters' },
  budget_exceeded:  { color: '#fbbf24', label: 'Budget agotado' },
  max_failures:     { color: '#f87171', label: 'Demasiados fallos' },
  patience_reached: { color: '#fbbf24', label: 'Sin mejora' },
  stopped:          { color: '#6b7280', label: 'Detenido' },
  error:            { color: '#ef4444', label: 'Error' },
}

// ── Estilos ────────────────────────────────────────────────────────────────────

const S = {
  bar: {
    display: 'flex',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: 12,
    background: '#111827',
    border: '1px solid #1f2937',
    borderRadius: 6,
    padding: '8px 12px',
    fontFamily: 'monospace',
    fontSize: 11,
  },
  chip: {
    display: 'flex',
    alignItems: 'center',
    gap: 4,
  },
  chipLabel: { color: '#6b7280', fontSize: 10 },
  chipValue: (color) => ({ color, fontWeight: 'bold', fontSize: 12 }),
}

// ── Component ──────────────────────────────────────────────────────────────────

export default function LLMSummaryBar({ runStatus, iterations }) {
  if (!runStatus) return null

  const iters = iterations || []
  const total = iters.length
  const passed = iters.filter(i => i.outcome === 'pass').length
  const skipped = iters.filter(i => i.outcome === 'skipped').length
  const failed = total - passed - skipped
  const totalCost = iters.reduce((s, i) => s + (i.cost_usd || 0), 0)
  const totalTokens = iters.reduce((s, i) => s + (i.tokens_in || 0) + (i.tokens_out || 0), 0)
  const bestFitness = iters.length > 0
    ? Math.max(...iters.map(i => i.fitness_score ?? 0))
    : null

  const maxIters = runStatus.max_iterations ?? '—'
  const stopReason = runStatus.status === 'completed' || runStatus.status === 'stopped'
    ? runStatus.stop_reason
    : null
  const stopMeta = stopReason ? STOP_REASON_META[stopReason] : null

  return (
    <div style={S.bar}>
      {/* Iters */}
      <div style={S.chip}>
        <span style={S.chipLabel}>Iters</span>
        <span style={S.chipValue('#e5e7eb')}>{total}/{maxIters}</span>
      </div>

      {/* PASS */}
      <div style={S.chip}>
        <span style={S.chipLabel}>PASS</span>
        <span style={S.chipValue('#22c55e')}>{passed}</span>
      </div>

      {/* FAIL */}
      <div style={S.chip}>
        <span style={S.chipLabel}>FAIL</span>
        <span style={S.chipValue('#f87171')}>{failed}</span>
      </div>

      {/* SKIP */}
      <div style={S.chip}>
        <span style={S.chipLabel}>SKIP</span>
        <span style={S.chipValue('#6b7280')}>{skipped}</span>
      </div>

      {/* Best Fitness */}
      {bestFitness != null && (
        <div style={S.chip}>
          <span style={S.chipLabel}>Best Fitness</span>
          <span style={S.chipValue(bestFitness >= 0.6 ? '#4ade80' : bestFitness >= 0.4 ? '#fbbf24' : '#f87171')}>
            {formatNumber(bestFitness, 3)}
          </span>
        </div>
      )}

      {/* Cost */}
      <div style={S.chip}>
        <span style={S.chipLabel}>Cost</span>
        <span style={S.chipValue('#fbbf24')}>${formatNumber(totalCost, 3)}</span>
      </div>

      {/* Tokens */}
      {totalTokens > 0 && (
        <div style={S.chip}>
          <span style={S.chipLabel}>Tokens</span>
          <span style={S.chipValue('#93c5fd')}>{formatNumber(totalTokens, 0)}</span>
        </div>
      )}

      {/* Stop Reason */}
      {stopMeta && (
        <div style={S.chip}>
          <span style={S.chipLabel}>Fin:</span>
          <span style={S.chipValue(stopMeta.color)}>{stopMeta.label}</span>
        </div>
      )}
    </div>
  )
}
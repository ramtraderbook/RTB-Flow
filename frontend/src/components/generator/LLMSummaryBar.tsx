import { formatNumber } from '../../utils/format'

// ── Stop reason metadata ───────────────────────────────────────────────────────
// early: true = terminó ANTES de MAX_ITERATIONS por razón interna del loop

const STOP_REASON_META: Record<string, any> = {
  target_reached:   { color: '#22c55e', label: 'Candidatas de Cribado alcanzadas', icon: '✓', early: false, hint: 'El run alcanzó las candidatas de Cribado requeridas.' },
  max_iterations:   { color: '#3b82f6', label: 'Completado',                 icon: '✓', early: false, hint: 'El run completó todas las iteraciones configuradas.' },
  budget_exceeded:  { color: '#fbbf24', label: 'Budget agotado',             icon: '⚠', early: true,  hint: 'El run se detuvo porque superó el presupuesto USD configurado.' },
  budget_reservation_exhausted: { color: '#fbbf24', label: 'Presupuesto insuficiente para la próxima llamada', icon: '⚠', early: true, hint: 'El run se detuvo porque la reserva máxima de la próxima llamada excedería el presupuesto USD configurado.' },
  repeated_abstention: { color: '#fbbf24', label: 'Detenida por abstenciones repetidas del modelo', icon: '⚠', early: true, hint: 'El modelo respondió sin una estrategia dos veces seguidas. El costo ya incurrido se mantiene.' },
  max_failures:     { color: '#f87171', label: 'Fallos consecutivos',        icon: '✕', early: true,  hint: 'El run se detuvo porque acumuló demasiados fallos seguidos (max_failures).' },
  patience_reached: { color: '#fbbf24', label: 'Sin mejora (patience)',      icon: '⚠', early: true,  hint: 'El run se detuvo porque no hubo mejora en el fitness por N iteraciones.' },
  stopped:          { color: '#6b7280', label: 'Detenido externamente',      icon: '■', early: true,  hint: 'El run fue detenido manualmente antes de completarse.' },
  error:            { color: '#ef4444', label: 'Error fatal',                icon: '✕', early: true,  hint: 'El run se detuvo por un error no recuperable.' },
}

// ── Estilos ────────────────────────────────────────────────────────────────────

const S: Record<string, any> = {
  bar: {
    display: 'flex',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: 12,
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
  dynamicAlert: {
    display: 'flex',
    flexDirection: 'column',
    alignItems: 'flex-start',
    gap: 2,
    padding: '4px 8px',
    borderRadius: 6,
    border: '1px solid #f59e0b55',
    background: '#f59e0b14',
  },
}

// ── Component ──────────────────────────────────────────────────────────────────

export default function LLMSummaryBar({ runStatus, iterations }: { runStatus?: any; iterations?: any[] }) {
  if (!runStatus) return null

  const iters = iterations || []
  const total = iters.length
  const passed = iters.filter(i => i.outcome === 'pass').length
  const skipped = iters.filter(i => i.outcome === 'skipped').length
  const duplicates = iters.length ? iters.filter(i => i.outcome === 'duplicate').length : (runStatus.duplicate_count ?? 0)
  // Filas provisionales (en curso) no cuentan como failed ni como skipped
  const IN_PROGRESS_OUTCOMES = new Set(['backtesting', 'in_progress', 'prompting', 'validating'])
  const inProgress = iters.filter(i => IN_PROGRESS_OUTCOMES.has(i.outcome)).length
  const failed = total - passed - skipped - inProgress - (iters.length ? duplicates : 0)
  const totalCost = iters.reduce((s, i) => s + (i.cost_usd || 0), 0)
  const totalTokens = iters.reduce((s, i) => s + (i.tokens_in || 0) + (i.tokens_out || 0), 0)
  const bestFitness = iters.length > 0
    ? Math.max(...iters.map(i => i.fitness_score ?? 0))
    : null

  const completedWithLatency = iters
    .filter(i => !IN_PROGRESS_OUTCOMES.has(i.outcome) && Number.isFinite(i.latency_ms) && i.latency_ms > 0)
    .slice()
    .sort((a, b) => {
      const aId = Number.isFinite(a.id) ? a.id : 0
      const bId = Number.isFinite(b.id) ? b.id : 0
      return aId - bId
    })

  const recentLatencyWindow = completedWithLatency.slice(-3)
  const recentLatencyAvgMs = recentLatencyWindow.length >= 2
    ? recentLatencyWindow.reduce((sum, i) => sum + i.latency_ms, 0) / recentLatencyWindow.length
    : null
  const showDynamicLatencyWarning = recentLatencyAvgMs != null && recentLatencyAvgMs >= 20000
  const recentLatencyAvgSecs = recentLatencyAvgMs != null ? recentLatencyAvgMs / 1000 : null

  const maxIters = runStatus.max_iterations ?? '—'
  const stopReason = runStatus.status === 'completed' || runStatus.status === 'stopped'
    ? runStatus.stop_reason
    : null
  const stopMeta = stopReason ? (Object.hasOwn(STOP_REASON_META, stopReason) ? STOP_REASON_META[stopReason] : { color: '#94a3b8', label: stopReason, icon: '■', early: false }) : null

  return (
    <div className="bg-panel gen-llm-summary" style={S.bar}>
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

      <div style={S.chip}>
        <span style={S.chipLabel}>duplicadas</span>
        <span style={S.chipValue('#a78bfa')}>{duplicates}</span>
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

      {/* Dynamic latency warning */}
      {showDynamicLatencyWarning && (
        <div style={S.dynamicAlert} title="Warning dinámico basado en la latencia real de las últimas iteraciones completadas.">
          <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
            <span style={S.chipLabel}>Latencia</span>
            <span style={S.chipValue('#f59e0b')}>
              ⚠ Alta detectada: promedio {formatNumber(recentLatencyAvgSecs, 1)}s/iter
            </span>
          </div>
          <span style={{ color: '#fcd34d', fontSize: 10, lineHeight: 1.3 }}>
            Basado en las últimas {recentLatencyWindow.length} iteraciones completadas.
          </span>
        </div>
      )}

      {/* Stop Reason */}
      {stopMeta && (
        <div style={{ ...S.chip, flexDirection: 'column', alignItems: 'flex-start', gap: 2 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
            <span style={S.chipLabel}>Fin del run:</span>
            <span style={{
              ...S.chipValue(stopMeta.color),
              background: stopMeta.early ? `${stopMeta.color}22` : 'transparent',
              border: stopMeta.early ? `1px solid ${stopMeta.color}55` : 'none',
              borderRadius: 4,
              padding: stopMeta.early ? '1px 6px' : '0',
            }}>
              {stopMeta.icon} {stopMeta.label}
            </span>
          </div>
          {stopMeta.early && (
            <span style={{ color: '#9ca3af', fontSize: 10, maxWidth: 260, lineHeight: 1.3 }}>
              {stopMeta.hint}
            </span>
          )}
        </div>
      )}
    </div>
  )
}

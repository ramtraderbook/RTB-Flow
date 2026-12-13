export type RunStatusTone = 'info' | 'positive' | 'warning' | 'negative' | 'neutral'
type Input = { status?: string | null; milestone_state?: string | null; state?: string | null; active?: boolean | null; completed_at?: string | null; run_type?: string | null }
type Result = { label: string; tone: RunStatusTone }

const REASONS: Record<string, string> = {
  repeated_abstention: 'Detenida por abstenciones repetidas del modelo',
  empty_shortlist: 'sin candidatas en la lista corta',
  shortlist_exhausted: 'lista corta agotada (ninguna pasó el Replay)',
  missing_signal_ledger: 'sin registro de señales',
  bounded_preflight_rejected: 'prevalidación acotada rechazada',
  insufficient_distinct_canonical_yamls: 'YAML canónicos distintos insuficientes',
  generator_error: 'error del generador',
  fidelity_gates_stale: 'controles de fidelidad desactualizados',
  validation_retries_exhausted: 'reintentos de validación agotados',
}

export function milestoneReasonLabel(reason: string): string {
  return REASONS[reason] ?? 'motivo no reconocido'
}

/** Resolve persisted and live run states without exposing backend enums. */
export function resolveRunStatus(run: Input): Result {
  const milestone = run.milestone_state ?? run.state
  const terminal: Record<string, Result> = {
    VALIDATED: { label: 'Validada', tone: 'positive' },
    COMPLETED_NO_VALIDATED_CANDIDATE: { label: 'Sin candidata validada', tone: 'warning' },
    REJECTED: { label: 'Rechazada', tone: 'negative' },
    FAILED: { label: 'Fallida', tone: 'negative' },
    STOPPED: { label: 'Detenida', tone: 'warning' },
    CANCELLED: { label: 'Detenida', tone: 'warning' },
  }
  if (milestone && terminal[milestone]) return terminal[milestone]
  const status = run.status?.toLowerCase()
  const inactive = run.active === false || Boolean(run.completed_at) || ['completed', 'stopped', 'failed', 'error', 'cancelled'].includes(status ?? '')
  if (milestone === 'VALIDATING') return inactive ? { label: 'Validación sin terminar', tone: 'warning' } : { label: 'Validando (Replay)', tone: 'info' }
  if (milestone && !['GENERATING', 'SHORTLISTED', 'DISPATCHING'].includes(milestone)) return { label: 'Desconocido', tone: 'neutral' }
  if (status === 'failed' || status === 'error') return { label: 'Fallida', tone: 'negative' }
  if (status === 'paused') return { label: 'Pausada', tone: 'warning' }
  if (milestone && inactive) return { label: 'Detenida', tone: 'warning' }
  if (status === 'completed') return { label: 'Completada', tone: 'positive' }
  if (status === 'stopped' || status === 'cancelled') return { label: 'Detenida', tone: 'warning' }
  if (milestone || ['started', 'pending', 'in_progress', 'running', 'generating', 'backtesting'].includes(status ?? '') || run.active === true) return inactive ? { label: 'Detenida', tone: 'warning' } : { label: 'Generando', tone: 'info' }
  return { label: 'Desconocido', tone: 'neutral' }
}

import { describe, expect, it } from 'vitest'
import { milestoneReasonLabel, resolveRunStatus } from './runStatus'

describe('milestoneReasonLabel', () => {
  it.each([
    ['bounded_preflight_rejected', 'prevalidación acotada rechazada'],
    ['empty_shortlist', 'sin candidatas en la lista corta'],
    ['shortlist_exhausted', 'lista corta agotada (ninguna pasó el Replay)'],
    ['missing_signal_ledger', 'sin registro de señales'],
    ['insufficient_distinct_canonical_yamls', 'YAML canónicos distintos insuficientes'],
    ['generator_error', 'error del generador'],
    ['fidelity_gates_stale', 'controles de fidelidad desactualizados'],
    ['validation_retries_exhausted', 'reintentos de validación agotados'],
    ['FUTURE_REASON', 'motivo no reconocido'],
  ])('translates %s', (reason, label) => expect(milestoneReasonLabel(reason)).toBe(label))
})

describe('resolveRunStatus', () => {
  it.each([
    [{ status: 'completed', milestone_state: 'VALIDATING', active: false }, 'Validación sin terminar', 'warning'],
    [{ status: 'completed', run_type: 'llm', active: false }, 'Completada', 'positive'],
    [{ status: 'in_progress', milestone_state: 'VALIDATING', active: true }, 'Validando (Replay)', 'info'],
    [{ status: 'completed', milestone_state: 'VALIDATED', active: false }, 'Validada', 'positive'],
    [{ status: 'completed', milestone_state: 'COMPLETED_NO_VALIDATED_CANDIDATE', active: false }, 'Sin candidata validada', 'warning'],
    [{ status: 'failed', milestone_state: 'FAILED', active: false }, 'Fallida', 'negative'],
    [{ status: 'paused', active: true }, 'Pausada', 'warning'],
    ...['pending', 'in_progress', 'running', 'backtesting'].map(status => [{ status, run_type: 'auto' }, 'Generando', 'info'] as const),
    [{ status: 'completed', run_type: 'auto' }, 'Completada', 'positive'],
    [{ status: 'error', run_type: 'manual' }, 'Fallida', 'negative'],
    [{ status: 'generating', active: false }, 'Detenida', 'warning'],
    [{ status: 'completed', milestone_state: 'FUTURE_STATE', active: false }, 'Desconocido', 'neutral'],
  ] as const)('maps %o', (input, label, tone) => {
    expect(resolveRunStatus(input)).toEqual({ label, tone })
  })
})

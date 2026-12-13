import { describe, expect, it } from 'vitest'
import { resolveRunStatus } from './runStatus'

describe('resolveRunStatus', () => {
  it.each([
    [{ status: 'completed', milestone_state: 'VALIDATING', active: false }, 'Validación sin terminar', 'warning'],
    [{ status: 'completed', run_type: 'llm', active: false }, 'Completada', 'positive'],
    [{ status: 'in_progress', milestone_state: 'VALIDATING', active: true }, 'Validando (Replay)', 'info'],
    [{ status: 'completed', milestone_state: 'VALIDATED', active: false }, 'Validada', 'positive'],
    [{ status: 'completed', milestone_state: 'COMPLETED_NO_VALIDATED_CANDIDATE', active: false }, 'Sin candidata validada', 'warning'],
    [{ status: 'failed', milestone_state: 'FAILED', active: false }, 'Fallida', 'negative'],
    [{ status: 'paused', active: true }, 'Pausada', 'warning'],
    [{ status: 'generating', active: false }, 'Detenida', 'warning'],
    [{ status: 'completed', milestone_state: 'FUTURE_STATE', active: false }, 'Desconocido', 'neutral'],
  ] as const)('maps %o', (input, label, tone) => {
    expect(resolveRunStatus(input)).toEqual({ label, tone })
  })
})

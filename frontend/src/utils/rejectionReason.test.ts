import { describe, expect, it } from 'vitest'
import { rejectionReason } from './rejectionReason'

const activity = { activity_gate: { verdict: 'rejected', rule: 'min_trades', observed: 3, required: 5 } }

describe('rejectionReason', () => {
  it('names the layer and summary of a stored rejection, also when serialized', () => {
    expect(rejectionReason({ outcome: 'fail_parse', rejection_layer: 'parse',
      rejection_details: { layer: 'parse', summary: 'YAML inválido' } })).toBe('Parse: YAML inválido')
    expect(rejectionReason({ outcome: 'fail_validate', rejection_layer: 'cribado_gate',
      rejection_details: JSON.stringify({ layer: 'cribado_gate', summary: 'depth no disponible' }) }))
      .toBe('Gate Cribado: depth no disponible')
  })

  it('labels config rejections', () => {
    expect(rejectionReason({ outcome: 'fail_validate', rejection_layer: 'config', rejection_details: { summary: 'deshabilitada' } }))
      .toBe('Configuración: deshabilitada')
  })

  it('labels typed schema failures', () => {
    expect(rejectionReason({ outcome: 'fail_validate', rejection_layer: 'schema', rejection_details: { summary: 'draft inválido' } }))
      .toBe('Schema tipado: draft inválido')
  })

  it('labels critic rejections', () => {
    expect(rejectionReason({ outcome: 'fail_validate', rejection_layer: 'critic', rejection_details: { summary: 'incompatible_conditions' } }))
      .toBe('Crítico causal: incompatible_conditions')
  })

  it('explains the exact Cribado activity rule with observed and required values', () => {
    expect(rejectionReason({ outcome: 'fail_fitness', fitness_json: { screening_evidence: activity } }))
      .toBe('Actividad min_trades: 3 (requerido 5)')
    expect(rejectionReason({ outcome: 'fail_fitness', fitness_json: JSON.stringify({ screening_evidence: activity }) }))
      .toBe('Actividad min_trades: 3 (requerido 5)')
  })

  it('labels the financial prefilter as approximate and falls back to the first failure', () => {
    expect(rejectionReason({ outcome: 'fail_fitness', fitness_json: { screening_evidence: {
      financial_prefilter: { verdict: 'rejected', failures: ['PF 0.8 < 1.0'] } } } }))
      .toBe('Prefiltro aprox.: PF 0.8 < 1.0')
    expect(rejectionReason({ outcome: 'fail_fitness', filter_failures: '["DD 30% > 15%"]' })).toBe('DD 30% > 15%')
  })

  it('shows duplicates but never treats legacy same-thesis annotations as rejection reasons', () => {
    expect(rejectionReason({ outcome: 'duplicate', rejection_layer: 'duplicate', rejection_details: { summary: 'duplicate of run r strategy 1' } }))
      .toBe('Duplicada: duplicate of run r strategy 1')
    expect(rejectionReason({ outcome: 'pass', rejection_layer: 'same_thesis', rejection_details: { summary: 'same thesis as run r strategy 1' } }))
      .toBe('')
    expect(rejectionReason({ outcome: 'fail_fitness', rejection_layer: 'same_thesis', rejection_details: { summary: 'same thesis' }, filter_failures: ['PF bajo'] })).toBe('PF bajo')
  })

  it('says nothing for passes or rows without evidence', () => {
    expect(rejectionReason({ outcome: 'pass', filter_failures: ['x'] })).toBe('')
    expect(rejectionReason({ outcome: 'fail_backtest' })).toBe('')
  })
})

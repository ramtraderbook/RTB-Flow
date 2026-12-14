import { describe, expect, it } from 'vitest'
import { gateLabel } from './gateLabels'

describe('campaign gate labels', () => {
  it('labels Monte Carlo while preserving existing and unknown gates', () => {
    expect(gateLabel('monte_carlo')).toBe('Monte Carlo')
    expect(gateLabel('sensitivity')).toBe('Sensibilidad')
    expect(gateLabel('unknown')).toBe('unknown')
  })
})

import { describe, expect, it } from 'vitest'
import { fmtNum } from './signalsCatalog'

// Contrato de formato numérico del proyecto (CLAUDE.md): punto de miles, coma decimal.
// es-ES/es NO agrupan miles para números < 5 dígitos (bug); es-AR sí.
describe('fmtNum', () => {
  it('agrupa miles con punto y decimales con coma (es-AR)', () => {
    expect(fmtNum(1234.5)).toBe('1.234,50')
  })

  it('agrupa correctamente números más grandes', () => {
    expect(fmtNum(95432.5)).toBe('95.432,50')
  })

  it('no agrega punto de miles si no corresponde', () => {
    expect(fmtNum(999.5)).toBe('999,50')
  })

  it('devuelve el sentinel "?" para valores nulos', () => {
    expect(fmtNum(null)).toBe('?')
  })
})

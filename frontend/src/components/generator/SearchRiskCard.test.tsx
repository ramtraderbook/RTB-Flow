import { expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import SearchRiskCard from './SearchRiskCard'

const risk = (attempts: { iterations: number | null; candidates: number | null; rejections: Record<string, number> }) => ({
  attempts,
  robustness: { fase_c: 'rejected', wfo_oos: 'missing', dsr: 'missing', pbo: 'missing' },
  sample_warnings: ['low_trades', 'short_window'],
  replay_approval: 'missing',
})

it('shows rejected and missing evidence without treating it as passed', () => {
  render(<SearchRiskCard risk={risk({ iterations: 2, candidates: 3, rejections: { validation: 1 } })} />)
  expect(screen.getByText(/Fase C: rechazado/)).toBeInTheDocument()
  expect(screen.getAllByText(/sin evidencia vinculada/)).toHaveLength(3)
  expect(screen.getByText(/pocos trades/)).toBeInTheDocument()
  expect(screen.getByText(/Replay completo: sin evidencia/)).toBeInTheDocument()
})

it('names persisted strategy rows through the current iteration without inventing an index', () => {
  render(<SearchRiskCard risk={risk({ iterations: 4, candidates: 2, rejections: { validation: 1, duplicate: 1, custom_stage: 1 } })} />)
  const scope = screen.getByText(/estrategias persistidas hasta esta iteración: 2/)
  expect(scope).toHaveTextContent('Iteraciones hasta esta: 4')
  expect(scope).toHaveTextContent('no pases de Cribado ni el total del run')
  expect(scope.textContent).not.toMatch(/iteración \d/)
  expect(screen.getByText(/Rechazos por etapa hasta esta iteración: Validación: 1 · Duplicadas: 1 · custom_stage: 1/)).toBeInTheDocument()
})

it('keeps an unknown candidate scope unknown and preserves a real zero', () => {
  const { rerender } = render(<SearchRiskCard risk={risk({ iterations: null, candidates: null, rejections: {} })} />)
  expect(screen.getByText(/estrategias persistidas hasta esta iteración: desconocido/)).toBeInTheDocument()
  expect(screen.getByText(/Iteraciones hasta esta: desconocido/)).toBeInTheDocument()
  expect(screen.getByText(/Rechazos por etapa hasta esta iteración: sin datos/)).toBeInTheDocument()
  rerender(<SearchRiskCard risk={risk({ iterations: 0, candidates: 0, rejections: {} })} />)
  expect(screen.getByText(/estrategias persistidas hasta esta iteración: 0/)).toBeInTheDocument()
  expect(screen.getByText(/Fase C: rechazado/)).toBeInTheDocument()
})

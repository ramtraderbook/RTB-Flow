import { expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import SearchRiskCard from './SearchRiskCard'

it('shows rejected and missing evidence without treating it as passed', () => {
  render(<SearchRiskCard risk={{ attempts: { iterations: 2, candidates: 3, rejections: { validation: 1 } }, robustness: { fase_c: 'rejected', wfo_oos: 'missing', dsr: 'missing', pbo: 'missing' }, sample_warnings: ['low_trades', 'short_window'], replay_approval: 'missing' }} />)
  expect(screen.getByText(/Fase C: rechazado/)).toBeInTheDocument()
  expect(screen.getAllByText(/sin evidencia vinculada/)).toHaveLength(3)
  expect(screen.getByText(/pocos trades/)).toBeInTheDocument()
  expect(screen.getByText(/Replay completo: sin evidencia/)).toBeInTheDocument()
})

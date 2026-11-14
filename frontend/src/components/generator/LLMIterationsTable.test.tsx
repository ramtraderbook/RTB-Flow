import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import LLMIterationsTable from './LLMIterationsTable'

describe('LLMIterationsTable', () => {
  it('shows same-thesis annotation separately from the fitness rejection', () => {
    render(<LLMIterationsTable iterations={[{ id: 1, outcome: 'fail_fitness', filter_failures: ['PF bajo'], cross_run_note: 'same thesis as run prior strategy 1' }]} />)
    expect(screen.getByText(/Misma tesis: same thesis as run prior strategy 1/)).toBeInTheDocument()
    expect(screen.getAllByText('PF bajo').length).toBeGreaterThan(0)
  })
})

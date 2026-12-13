import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import LLMFunnel from './LLMFunnel'

it('shows ratios from received stages and the screening rejection total', () => {
  render(<LLMFunnel funnel={{ candidates: 1, stages: [
    { stage: 'llm_response', entered: 10, rejected: 2 },
    { stage: 'parse', entered: 8, rejected: 3 },
    { stage: 'screening', entered: 5, rejected: 4 },
  ], by_screening_rule: { min_trades: 4 } }} />)
  expect(screen.getByText('% sobre etapa anterior')).toBeInTheDocument()
  expect(screen.getByText('80,0%')).toBeInTheDocument()
  expect(screen.getByText(/Total: 4/)).toBeInTheDocument()
})

it('labels abstentions separately from parse failures', () => {
  render(<LLMFunnel funnel={{ candidates: 0, stages: [
    { stage: 'abstention', entered: 2, rejected: 2 },
    { stage: 'parse', entered: 0, rejected: 0 },
  ] }} />)
  expect(screen.getByText('Abstención').closest('tr')).toHaveTextContent('2 rechazadas')
  expect(screen.getByText('Parse YAML').closest('tr')).toHaveTextContent('0 rechazadas')
})

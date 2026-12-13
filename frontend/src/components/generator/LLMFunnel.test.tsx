import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import LLMFunnel from './LLMFunnel'

it('labels abstentions separately from parse failures', () => {
  render(<LLMFunnel funnel={{ candidates: 0, stages: [
    { stage: 'abstention', entered: 2, rejected: 2 },
    { stage: 'parse', entered: 0, rejected: 0 },
  ] }} />)
  expect(screen.getByText('Abstención').closest('tr')).toHaveTextContent('2 rechazadas')
  expect(screen.getByText('Parse YAML').closest('tr')).toHaveTextContent('0 rechazadas')
})

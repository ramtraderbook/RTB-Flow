import { fireEvent, render, screen } from '@testing-library/react'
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

it('distinguishes bar extent from the percentage over the previous stage', () => {
  render(<LLMFunnel funnel={{ candidates: 1, stages: [
    { stage: 'llm_response', entered: 10, rejected: 2 },
    { stage: 'parse', entered: 8, rejected: 0 },
    { stage: 'validation', entered: 8, rejected: 0 },
  ] }} />)
  expect(screen.getByText('Barra: % de la primera etapa')).toBeInTheDocument()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Embudo de iteraciones' }))
  expect(screen.getByText('Barra: % de entradas de la primera etapa principal')).toBeInTheDocument()
  expect(screen.getByText('% sobre etapa anterior')).toBeInTheDocument()
  const row = screen.getByText('Validación').closest('tr')!
  expect(row).toHaveTextContent('100,0%')
  expect(row.querySelector('[data-funnel-bar]')).toHaveStyle({ width: '80%' })
})

it('explains unavailable bases and preserves zero and negative handling', () => {
  const { rerender } = render(<LLMFunnel funnel={{ stages: [
    { stage: 'parse', entered: 0, rejected: 0 },
    { stage: 'validation', entered: -2, rejected: 0 },
  ] }} />)
  expect(screen.queryByText(/Base inicial ausente o ≤ 0: barra 0/)).not.toBeInTheDocument()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Embudo de iteraciones' }))
  expect(screen.getByText(/Base inicial ausente o ≤ 0: barra 0/)).toBeInTheDocument()
  expect(screen.getByRole('tooltip')).toHaveTextContent('Etapas principales: sin abstención. Base inicial ausente o ≤ 0: barra 0; entradas ausentes: barra 0; barra limitada a 0–100%. Primera etapa, abstención, entradas ausentes o base anterior ausente o ≤ 0: —.')
  expect(screen.getByText('Validación').closest('tr')).toHaveTextContent('—')
  expect(screen.getByText('Validación').closest('tr')!.querySelector('[data-funnel-bar]')).toHaveStyle({ width: '0%' })
  rerender(<LLMFunnel funnel={{ stages: [
    { stage: 'parse', entered: 10, rejected: 0 },
    { stage: 'validation', entered: -2, rejected: 0 },
  ] }} />)
  expect(screen.getByText('Validación').closest('tr')).toHaveTextContent('-20,0%')
  expect(screen.getByText('Validación').closest('tr')!.querySelector('[data-funnel-bar]')).toHaveStyle({ width: '0%' })
})

it('labels abstentions separately from parse failures', () => {
  render(<LLMFunnel funnel={{ candidates: 0, stages: [
    { stage: 'abstention', entered: 2, rejected: 2 },
    { stage: 'parse', entered: 0, rejected: 0 },
  ] }} />)
  expect(screen.getByText('Abstención').closest('tr')).toHaveTextContent('2 rechazadas')
  expect(screen.getByText('Parse YAML').closest('tr')).toHaveTextContent('0 rechazadas')
})

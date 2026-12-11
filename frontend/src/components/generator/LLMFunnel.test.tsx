import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import LLMFunnel from './LLMFunnel'

it('labels candidates as Cribado passes and an emitted duplicate stage', () => {
  render(<LLMFunnel funnel={{
    candidates: 2,
    stages: [
      { stage: 'validation', entered: 4, rejected: 1 },
      { stage: 'duplicate', entered: 3, rejected: 1 },
      { stage: 'screening', entered: 2, rejected: 0 },
    ],
  }} />)
  expect(screen.getByText('Candidatas: 2')).toBeInTheDocument()
  expect(screen.getByText(/pases de Cribado, no aprobaciones/)).toBeInTheDocument()
  expect(screen.getByRole('rowheader', { name: 'Duplicadas' })).toBeInTheDocument()
  expect(screen.getByRole('rowheader', { name: 'Cribado' })).toBeInTheDocument()
  expect(screen.getByText('0 rechazadas')).toHaveStyle({ color: '#94a3b8' })
})

it('renders every emitted duplicate stage row', () => {
  render(<LLMFunnel funnel={{
    candidates: 1,
    stages: [
      { stage: 'duplicate', entered: 3, rejected: 1 },
      { stage: 'duplicate', entered: 2, rejected: 1 },
    ],
  }} />)
  expect(screen.getAllByRole('rowheader', { name: 'Duplicadas' })).toHaveLength(2)
  expect(screen.getAllByText('1 rechazadas')).toHaveLength(2)
})

it('does not invent a duplicate stage or a zero pass count', () => {
  const { rerender } = render(<LLMFunnel funnel={{ stages: [{ stage: 'parse', entered: 1, rejected: 1 }] }} />)
  expect(screen.getByText('Candidatas: desconocido')).toBeInTheDocument()
  expect(screen.queryByText('Candidatas: 0')).not.toBeInTheDocument()
  expect(screen.queryByRole('rowheader', { name: 'Duplicadas' })).not.toBeInTheDocument()
  expect(screen.getByRole('rowheader', { name: 'Parse YAML' })).toBeInTheDocument()
  rerender(<LLMFunnel funnel={{ candidates: 0, stages: [{ stage: 'screening', entered: 1, rejected: 1 }] }} />)
  expect(screen.getByText('Candidatas: 0')).toBeInTheDocument()
})

it('renders nothing without stages', () => {
  const { container, rerender } = render(<LLMFunnel />)
  expect(container).toBeEmptyDOMElement()
  rerender(<LLMFunnel funnel={{ candidates: 3 }} />)
  expect(container).toBeEmptyDOMElement()
})

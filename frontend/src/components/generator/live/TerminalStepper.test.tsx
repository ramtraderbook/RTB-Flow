import { render, screen } from '@testing-library/react'
import { it, expect } from 'vitest'
import MilestoneStepper from './MilestoneStepper'

it.each([
  ['VALIDATED', 'Validada', 'success'],
  ['COMPLETED_NO_VALIDATED_CANDIDATE', 'Rechazada', 'loss'],
  ['FAILED', 'Fallida', 'loss'],
])('renders terminal milestone %s as finished', (state, label, style) => {
  render(<MilestoneStepper state={state} />)
  const step = screen.getByText(label)
  expect(step).toHaveClass(style)
  expect(step).not.toHaveClass('active')
  expect(step).not.toHaveAttribute('aria-current')
})

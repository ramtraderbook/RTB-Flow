import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import MilestoneStepper from './MilestoneStepper'

describe('milestone stepper', () => {
  it.each([
    ['GENERATING', 'Generando y Cribado'],
    ['SHORTLISTED', 'Lista corta'],
    ['VALIDATING', 'Validación fuera de muestra'],
  ])('shows %s as the current step', (state, label) => {
    render(<MilestoneStepper state={state} hasHoldout />)
    expect(screen.getByText(label)).toHaveAttribute('aria-current', 'step')
  })

  it('does not describe historical validation as out of sample', () => {
    render(<MilestoneStepper state="VALIDATED" />)
    expect(screen.queryByText('Validación fuera de muestra')).not.toBeInTheDocument()
    expect(screen.getByText('Validación (sin holdout acreditado)')).toBeInTheDocument()
  })
})

import { fireEvent, render, screen } from '@testing-library/react'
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

  it('keeps the validation caveat concise and exposes the full explanation', () => {
    render(<MilestoneStepper state="VALIDATED" />)
    const full = 'Validada: Replay fresco acotado; no implica rentabilidad ni aprobación para operar.'
    expect(screen.queryByText(full)).not.toBeInTheDocument()
    expect(screen.getByText('Validada: no implica rentabilidad ni aprobación para operar.')).toBeInTheDocument()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Validada' }))
    expect(screen.getByRole('tooltip')).toHaveTextContent(full)
  })

  it('does not describe historical validation as out of sample', () => {
    render(<MilestoneStepper state="VALIDATED" />)
    expect(screen.queryByText('Validación fuera de muestra')).not.toBeInTheDocument()
    expect(screen.getByText('Validación (sin holdout acreditado)')).toBeInTheDocument()
  })
})

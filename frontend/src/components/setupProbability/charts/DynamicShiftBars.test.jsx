/**
 * DynamicShiftBars.test.jsx — spe-ui-upgrade FRONT 2 (data-viz) coverage:
 * the dynamic/sequential probability shift renders BOTH bars (unconditional
 * + conditional) with an arrow+text-label direction (never color alone, for
 * CVD safety), and never fabricates a comparison when there is no honest
 * unconditional base.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import DynamicShiftBars from './DynamicShiftBars'

describe('DynamicShiftBars', () => {
  it('renders both bars and an arrow+label showing an upward shift', () => {
    render(<DynamicShiftBars uncondPHat={0.3} uncondN={200} condPHat={0.5} condN={80} condStatus="OK" />)

    expect(screen.getByText('30,0%')).toBeInTheDocument()
    expect(screen.getByText('50,0%')).toBeInTheDocument()
    expect(screen.getByTestId('dynamic-shift-arrow')).toHaveTextContent('sube')
  })

  it('shows the down direction with a distinct arrow+label when probability decreases', () => {
    render(<DynamicShiftBars uncondPHat={0.6} uncondN={200} condPHat={0.3} condN={80} condStatus="OK" />)

    expect(screen.getByTestId('dynamic-shift-arrow')).toHaveTextContent('baja')
    expect(screen.getByText('▼').style.color).toBe('rgb(239, 68, 68)')
    expect(screen.getByText('baja')).toHaveStyle({ color: '#ef4444' })
    expect(screen.getByTestId('dynamic-shift-arrow').style.backgroundColor).toBe('rgb(8, 12, 29)')
  })

  it('renders an honest "datos insuficientes" (never "sin cambio") when the conditional cell is INSUFFICIENT_DATA', () => {
    render(<DynamicShiftBars uncondPHat={0.4} uncondN={150} condPHat={null} condN={4} condStatus="INSUFFICIENT_DATA" />)

    expect(screen.getByTestId('dynamic-shift-arrow')).toHaveTextContent('datos insuficientes')
    expect(screen.queryByText('sin cambio')).not.toBeInTheDocument()
    expect(screen.getByRole('group')).toHaveAttribute('aria-label', 'Cambio dinámico: dato condicional insuficiente')
    expect(screen.getByText('40,0%')).toBeInTheDocument()
  })

  it('still shows "sin cambio" for a genuine flat shift (both p_hats equal and sufficient)', () => {
    render(<DynamicShiftBars uncondPHat={0.4} uncondN={150} condPHat={0.4} condN={80} condStatus="OK" />)

    expect(screen.getByTestId('dynamic-shift-arrow')).toHaveTextContent('sin cambio')
    expect(screen.getByRole('group')).toHaveAttribute('aria-label', 'Cambio dinámico: sin cambio')
  })

  it('never fabricates a comparison when there is no honest unconditional counterpart', () => {
    const { container } = render(<DynamicShiftBars uncondPHat={null} condPHat={0.5} condN={80} condStatus="OK" />)
    expect(container).toBeEmptyDOMElement()
  })
})

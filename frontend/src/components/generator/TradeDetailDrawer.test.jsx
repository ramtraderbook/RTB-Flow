import React, { useState } from 'react'
import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import TradeDetailDrawer from './TradeDetailDrawer'
vi.mock('../../hooks/useStrategyEquityCurve', () => ({ default: () => ({ curve: [], loading: false, error: null }) }))
vi.mock('./EquityCurveChart', () => ({ default: () => <div>Curva</div> }))
function Host() {
  const [open, setOpen] = useState(false)
  return <><button onClick={() => setOpen(true)}>Abrir</button><TradeDetailDrawer trade={open ? { trade_idx: 1 } : null} strategyId={1} onClose={() => setOpen(false)} /></>
}
describe('TradeDetailDrawer', () => {
  it('focuses and traps the dialog, closes on Escape and restores focus', () => {
    render(<Host />)
    const trigger = screen.getByRole('button', {name: 'Abrir'})
    trigger.focus()
    fireEvent.click(trigger)
    const close = screen.getByRole('button', {name: 'Cerrar'})
    expect(document.activeElement).toBe(close)
    fireEvent.keyDown(close, {key: 'Tab', shiftKey: true})
    expect(document.activeElement).toBe(close)
    fireEvent.keyDown(close, {key: 'Escape'})
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(document.activeElement).toBe(trigger)
    fireEvent.click(trigger)
    fireEvent.click(screen.getByRole('button', {name: 'Cerrar'}))
    expect(document.activeElement).toBe(trigger)
  })
})

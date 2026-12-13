import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import UniverseSection from './UniverseSection'
import SizingSection from './SizingSection'

const S = { section: {}, row: {}, col: {}, label: {}, input: {}, checkRow: {}, checkBox: {} }

describe('ayuda de secciones AUTO', () => {
  it('mueve la explicación de General al popover y conserva el aviso bloqueante', () => {
    const text = 'ℹ Solo General activo — triggers disponibles: VWAP tap, Volume Profile, breakouts de niveles, OI flush, volumen inusual. Las señales son menos frecuentes que con Order Flow. Aumenta el rango de fechas si obtenés pocos trades.'
    const { rerender } = render(<UniverseSection c={{ modules: ['general'], num_indicators: [1, 2] }} setCombinator={vi.fn()} handleModuleToggle={vi.fn()} hasRequiredModules S={S} count={1} />)
    expect(screen.queryByText(text)).toBeNull()
    fireEvent.mouseEnter(screen.getByRole('button', { name: 'Ayuda: Universo de indicadores' }))
    expect(within(screen.getByRole('tooltip')).getByText(text)).toBeTruthy()
    rerender(<UniverseSection c={{ modules: [], num_indicators: [1, 2] }} setCombinator={vi.fn()} handleModuleToggle={vi.fn()} hasRequiredModules={false} S={S} count={1} />)
    expect(screen.getByText('⚠ Selecciona al menos General o Order Flow — sin módulos con indicadores required no se pueden generar estrategias.')).toBeTruthy()
  })

  it('mueve la explicación del monto fijo al popover del campo', () => {
    const text = 'Monto fijo por operación independiente del capital total'
    render(<SizingSection c={{ sizing_mode: 'fixed_usd', fixed_usd_amount: 100 }} setCombinator={vi.fn()} S={S} count={1} />)
    expect(screen.queryByText(text)).toBeNull()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Monto fijo AUTO' }))
    expect(within(screen.getByRole('tooltip')).getByText(text)).toBeTruthy()
    expect((screen.getByRole('spinbutton', { name: 'Monto fijo AUTO' }) as HTMLInputElement).value).toBe('100')
  })
})

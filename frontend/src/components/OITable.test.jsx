/**
 * Tests de regresión para OITable — sentinel de no-data del percentil OI.
 *
 * Contrato fijado: cuando no hay dato de percentil (null), la tabla muestra "—"
 * y NO fabrica un "50% neutral" (el viejo default 50 era una lectura falsa).
 * Con dato real, lo renderiza.
 *
 * El componente lee `oi` del store Zustand; sembramos el estado con setState.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import OITable from './OITable'
import useStore from '../hooks/useStore'

const baseOi = {
  value: 1000,
  trend_1h: 'flat',
  trend_4h: 'flat',
  change_1h_pct: 0,
  change_4h_pct: 0,
  change_day_pct: 0,
  high_24h: 1100,
  low_24h: 900,
  percentile_24h: null,
  percentile_week: null,
  divergence: { type: 'NEUTRAL', signal: 'NEUTRAL', oi_change_pct: 0, price_change_pct: 0 },
  flush: { detected: false, magnitude_pct: 0, direction: null, window_minutes: 0 },
  timestamp: 0,
}

function setOi(overrides) {
  useStore.setState({ oi: { ...baseOi, ...overrides } })
}

describe('OITable — no-data sentinel del percentil', () => {
  it('muestra "—" y no fabrica un 50% neutral cuando percentile_24h es null', () => {
    setOi({ percentile_24h: null, percentile_week: null })
    render(<OITable />)

    // El percentil inline bajo la barra de rango muestra el guion, no un número.
    expect(
      screen.getByText(
        (_, el) => el?.textContent?.replace(/\s+/g, ' ').trim() === '— (percentil)'
      )
    ).toBeInTheDocument()

    // Regresión: el viejo default 50 renderizaba "50,0%". No debe aparecer.
    expect(screen.queryByText('50,0%')).toBeNull()
  })

  it('renderiza el valor real del percentil cuando hay dato', () => {
    setOi({ percentile_24h: 73 })
    render(<OITable />)
    expect(screen.getByText('73,0%')).toBeInTheDocument()
  })
})

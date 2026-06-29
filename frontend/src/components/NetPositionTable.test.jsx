/**
 * Tests de regresión para NetPositionTable — no-data vs cero real.
 *
 * Contrato fijado:
 *  - Sin datos (indicator ausente) → "—", sin fabricar un "50-50 neutral".
 *  - Un 0% REAL se muestra como "0,0%", NO se oculta como no-data (el guard usa
 *    `?? null` + `!= null`, no `||`, para distinguir 0 de ausente).
 *
 * El componente lee indicators.general del store; sembramos con setState.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import NetPositionTable from './NetPositionTable'
import useStore from '../hooks/useStore'

function setGeneral(general) {
  useStore.setState({ indicators: { general, orderflow: {}, depth: {} } })
}

describe('NetPositionTable — no-data vs cero real', () => {
  it('muestra "—" cuando no hay datos (sin fabricar 50-50)', () => {
    setGeneral({})
    render(<NetPositionTable />)
    expect(screen.getByText(/Longs:\s*—/)).toBeInTheDocument()
    expect(screen.getByText(/Shorts:\s*—/)).toBeInTheDocument()
    // Regresión: no debe aparecer un percentil fabricado tipo "50,0%".
    expect(screen.queryByText('50,0%')).toBeNull()
  })

  it('muestra un 0% real en vez de ocultarlo como no-data', () => {
    setGeneral({ net_long_pct: 0, net_short_pct: 0, net_ls_ratio: 0 })
    render(<NetPositionTable />)
    expect(screen.getByText(/Longs:\s*0,0%/)).toBeInTheDocument()
    expect(screen.getByText(/Shorts:\s*0,0%/)).toBeInTheDocument()
  })

  it('renderiza valores reales de long/short', () => {
    setGeneral({ net_long_pct: 60.5, net_short_pct: 39.5, net_ls_ratio: 1.53, net_percentile_7d: 80 })
    render(<NetPositionTable />)
    expect(screen.getByText(/Longs:\s*60,5%/)).toBeInTheDocument()
    expect(screen.getByText(/Shorts:\s*39,5%/)).toBeInTheDocument()
  })
})

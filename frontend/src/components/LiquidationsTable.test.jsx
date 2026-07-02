import { describe, it, expect, afterEach } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import LiquidationsTable from './LiquidationsTable'
import useStore from '../hooks/useStore'

afterEach(cleanup)

// Las filas están virtualizadas (jsdom no hace layout → 0 filas renderizadas),
// así que testeamos comportamiento estable: header, estado vacío y count.
describe('LiquidationsTable', () => {
  it('muestra el header y NO EVENTS cuando no hay liquidaciones', () => {
    useStore.setState({ liquidations: [], liquidationSummary: null })
    render(<LiquidationsTable />)
    expect(screen.getByText('RAW LIQUIDATIONS')).toBeInTheDocument()
    // "NO EVENTS" aparece como badge de header y en el cuerpo cuando count=0.
    expect(screen.getAllByText(/NO EVENTS/).length).toBeGreaterThan(0)
  })

  it('con liquidaciones oculta NO EVENTS y refleja el count', () => {
    useStore.setState({
      liquidations: [
        { _seq: 1, timestamp: Date.now(), price: 60000, quantity: 1.5, side: 'SELL', liq_type: 'LONG', cascade_active: false },
        { _seq: 2, timestamp: Date.now(), price: 60010, quantity: 0.5, side: 'BUY', liq_type: 'SHORT', cascade_active: false },
      ],
      liquidationSummary: { readiness: 'mature' },
    })
    render(<LiquidationsTable />)
    expect(screen.getByText('RAW LIQUIDATIONS')).toBeInTheDocument()
    expect(screen.queryByText('NO EVENTS')).toBeNull()
    expect(screen.getByText('2')).toBeInTheDocument() // count badge del header
  })
})

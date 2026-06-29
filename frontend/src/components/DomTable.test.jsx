/**
 * Tests de regresión para DomTable — stale UX al desconectar el WS.
 *
 * Contrato fijado: cuando connected=false, el order book muestra el aviso
 * "Reconectando…" (incluso en el estado cold-start sin datos); conectado, no.
 *
 * El componente lee `connected` y `dom` del store; sembramos con setState.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import DomTable from './DomTable'
import useStore from '../hooks/useStore'

const emptyDom = { bids: [], asks: [], bid_total: 0, ask_total: 0, ratio: 0 }

describe('DomTable — stale UX al desconectar WS', () => {
  it('muestra "Reconectando…" cuando el WS está desconectado', () => {
    useStore.setState({ connected: false, dom: emptyDom })
    render(<DomTable />)
    expect(screen.getByText(/Reconectando/)).toBeInTheDocument()
  })

  it('no muestra el aviso de reconexión cuando está conectado', () => {
    useStore.setState({ connected: true, dom: emptyDom })
    render(<DomTable />)
    expect(screen.queryByText(/Reconectando/)).toBeNull()
  })
})

import { describe, it, expect, afterEach } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import SignalsHistoryPanel from './SignalsHistoryPanel'
import useSignalsStore from '../../stores/signalsStore'

afterEach(cleanup)

const ALL_FILTERS = { CRITICAL: true, IMPORTANT: true, INFO: true }

// Filas virtualizadas → testeamos header, estado vacío, count y footer (no virtualizados).
describe('SignalsHistoryPanel', () => {
  it('muestra el header y "Sin señales" cuando el buffer está vacío', () => {
    useSignalsStore.setState({ signals: [], filters: ALL_FILTERS })
    render(<SignalsHistoryPanel />)
    expect(screen.getByText('HISTÓRICO DE SEÑALES')).toBeInTheDocument()
    expect(screen.getByText('Sin señales para mostrar')).toBeInTheDocument()
  })

  it('con señales refleja el footer "Mostrando X de Y"', () => {
    useSignalsStore.setState({
      signals: [
        { id: 'a', ts: Date.now(), level: 'CRITICAL', source: 'AbsorptionDetector', label: 'test', tf: '5m' },
        { id: 'b', ts: Date.now(), level: 'INFO', source: 'DeltaCalculator', label: 'test2', tf: '1h' },
      ],
      filters: ALL_FILTERS,
    })
    render(<SignalsHistoryPanel />)
    expect(screen.getByText(/Mostrando 2 de 2/)).toBeInTheDocument()
  })

  it('el filtro por nivel reduce lo visible en el footer', () => {
    useSignalsStore.setState({
      signals: [
        { id: 'a', ts: Date.now(), level: 'CRITICAL', source: 'X', label: 't', tf: '5m' },
        { id: 'b', ts: Date.now(), level: 'INFO', source: 'Y', label: 't', tf: '1h' },
      ],
      filters: { CRITICAL: true, IMPORTANT: true, INFO: false }, // INFO apagado
    })
    render(<SignalsHistoryPanel />)
    expect(screen.getByText(/Mostrando 1 de 2/)).toBeInTheDocument()
  })
})

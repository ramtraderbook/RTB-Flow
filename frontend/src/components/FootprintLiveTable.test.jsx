import { describe, it, expect, afterEach } from 'vitest'
import { render, screen, cleanup, within } from '@testing-library/react'
import FootprintLiveTable from './FootprintLiveTable'
import useStore from '../hooks/useStore'

afterEach(cleanup)

// FootprintLiveTable (ORDER FLOW SNAPSHOT) es un panel complejo que lee muchos
// campos del store. Smoke test: renderiza sin crashear con un store mínimo y
// muestra su header — atrapa accesos a undefined, imports rotos, etc.
const TOOLTIP = 'libro incompleto, se está rellenando'

describe('FootprintLiveTable (ORDER FLOW SNAPSHOT)', () => {
  it('renderiza el header con un store mínimo', () => {
    useStore.setState({
      connected: true,
      connectedAt: Date.now(),
      lastHeartbeatAt: Date.now(),
      lastMarketDataAt: Date.now(),
      indicators: { general: {}, orderflow: {}, depth: {} },
      oi: {},
    })
    render(<FootprintLiveTable />)
    expect(screen.getByText('ORDER FLOW SNAPSHOT')).toBeInTheDocument()
  })

  it('muestra "—" con tooltip de libro incompleto cuando OB Depth es null', () => {
    useStore.setState({
      connected: true,
      connectedAt: Date.now(),
      lastHeartbeatAt: Date.now(),
      lastMarketDataAt: Date.now(),
      indicators: {
        general: {},
        orderflow: {},
        depth: {
          ob_depth_pressure: null,
          ob_depth_ratio_2pct: null,
          ob_depth_ratio_5pct: null,
          ob_depth_ratio_10pct: null,
        },
      },
      oi: {},
    })
    render(<FootprintLiveTable />)

    for (const label of ['Ratio 2%', 'Ratio 5%', 'Ratio 10%']) {
      const card = screen.getByText(label).parentElement
      expect(within(card).getByTitle(TOOLTIP)).toHaveTextContent('—')
    }
    // El badge de presión de la fila OrderBook también queda en "—" con tooltip.
    expect(screen.getAllByTitle(TOOLTIP).length).toBeGreaterThanOrEqual(4)
  })

  it('renderiza ratios y presión reales sin marcar libro incompleto', () => {
    useStore.setState({
      connected: true,
      connectedAt: Date.now(),
      lastHeartbeatAt: Date.now(),
      lastMarketDataAt: Date.now(),
      indicators: {
        general: {},
        orderflow: {},
        depth: {
          ob_depth_pressure: 'ASK_HEAVY',
          ob_depth_ratio_2pct: 1.23,
          ob_depth_ratio_5pct: 0.8,
          ob_depth_ratio_10pct: 0.5,
        },
      },
      oi: {},
    })
    render(<FootprintLiveTable />)

    expect(screen.getByText('1,23')).toBeInTheDocument()
    expect(screen.getByText('0,80')).toBeInTheDocument()
    expect(screen.getByText('0,50')).toBeInTheDocument()
    expect(screen.getByText('ASK pesado')).toBeInTheDocument()
    expect(screen.queryAllByTitle(TOOLTIP)).toHaveLength(0)
  })
})

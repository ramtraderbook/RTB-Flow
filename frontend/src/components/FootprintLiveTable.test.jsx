import { describe, it, expect, afterEach } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import FootprintLiveTable from './FootprintLiveTable'
import useStore from '../hooks/useStore'

afterEach(cleanup)

// FootprintLiveTable (ORDER FLOW SNAPSHOT) es un panel complejo que lee muchos
// campos del store. Smoke test: renderiza sin crashear con un store mínimo y
// muestra su header — atrapa accesos a undefined, imports rotos, etc.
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
})

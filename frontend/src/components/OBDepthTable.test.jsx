import { describe, it, expect, afterEach } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import OBDepthTable from './OBDepthTable'
import useStore from '../hooks/useStore'

const TOOLTIP = 'libro incompleto, se está rellenando'

afterEach(cleanup)

function setDepth(depth) {
  useStore.setState({
    indicators: { general: {}, orderflow: {}, depth },
  })
}

describe('OBDepthTable — libro incompleto vs datos reales', () => {
  it('muestra "—" con tooltip de libro incompleto cuando las bandas son null', () => {
    const depth = {
      ob_depth_pressure: null,
      dom_spread: null,
      dom_mid_price: null,
      dom_ratio: null,
    }
    for (const pct of ['1pct', '2pct', '5pct', '10pct']) {
      depth[`ob_depth_bid_${pct}`] = null
      depth[`ob_depth_ask_${pct}`] = null
      depth[`ob_depth_ratio_${pct}`] = null
      depth[`ob_depth_total_${pct}`] = null
    }
    setDepth(depth)
    render(<OBDepthTable />)

    // 4 profundidades × 4 celdas (bid/ask/ratio/presión) + badge global.
    const hints = screen.getAllByTitle(TOOLTIP)
    expect(hints.length).toBeGreaterThanOrEqual(17)
    for (const el of hints) expect(el).toHaveTextContent('—')
    expect(screen.queryByText('0,00 BTC')).toBeNull()
    expect(screen.queryByText('BALANCED')).toBeNull()
  })

  it('renderiza números reales sin tooltip cuando las bandas están cubiertas', () => {
    const depth = {
      ob_depth_pressure: 'BID_HEAVY',
      dom_spread: 0.1,
      dom_mid_price: 50000,
      dom_ratio: 1.5,
    }
    for (const pct of ['1pct', '2pct', '5pct', '10pct']) {
      depth[`ob_depth_bid_${pct}`] = 123.45
      depth[`ob_depth_ask_${pct}`] = 200
      depth[`ob_depth_ratio_${pct}`] = 1.25
      depth[`ob_depth_total_${pct}`] = 323.45
    }
    setDepth(depth)
    render(<OBDepthTable />)

    expect(screen.getAllByText('123,45 BTC')).toHaveLength(4)
    expect(screen.getAllByText('200,00 BTC')).toHaveLength(4)
    expect(screen.getAllByText('1,25')).toHaveLength(4)
    expect(screen.getAllByText('🟢 BID')).toHaveLength(4)
    expect(screen.getByText('BID HEAVY')).toBeInTheDocument()
    expect(screen.queryAllByTitle(TOOLTIP)).toHaveLength(0)
  })
})

/**
 * Tests de regresión + polish para DomTable.
 *
 * Contrato original: cuando connected=false, el order book muestra el aviso
 * "Reconectando…" (incluso en cold-start sin datos); conectado, no.
 *
 * Polish additivo: persistencia de group/follow en localStorage, spread readout,
 * barra de imbalance, y el helper puro computeCumulative.
 *
 * El componente lee `connected`, `dom` y `price.last` del store; sembramos con setState.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import DomTable, { computeCumulative } from './DomTable'
import useStore from '../hooks/useStore'

const emptyDom = { bids: [], asks: [], bid_total: 0, ask_total: 0, ratio: 0 }

// DOM sembrado no-vacío alrededor de $50.000
const nonEmptyDom = {
  bids: [
    [49990, 5],
    [49980, 3],
    [49970, 2],
  ],
  asks: [
    [50010, 4],
    [50020, 6],
    [50030, 1],
  ],
  bid_total: 10,
  ask_total: 11,
  ratio: 10 / 11,
  footprint: {},
}

function seedNonEmpty() {
  useStore.setState({
    connected: true,
    price: { last: 50000 },
    dom: nonEmptyDom,
  })
}

beforeEach(() => {
  localStorage.clear()
})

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

describe('computeCumulative (pura)', () => {
  it('suma corriente correcta y máximo = última suma', () => {
    const { cumulative, max } = computeCumulative([5, 3, 2])
    expect(cumulative).toEqual([5, 8, 10])
    expect(max).toBe(10)
  })

  it('trata null/undefined/0 como cero', () => {
    const { cumulative, max } = computeCumulative([null, 4, undefined, 0, 1])
    expect(cumulative).toEqual([0, 4, 4, 4, 5])
    expect(max).toBe(5)
  })

  it('array vacío → cumulative vacío y max 0', () => {
    const { cumulative, max } = computeCumulative([])
    expect(cumulative).toEqual([])
    expect(max).toBe(0)
  })
})

describe('DomTable — persistencia de group preset', () => {
  it('escribe el preset elegido en localStorage', () => {
    seedNonEmpty()
    render(<DomTable />)
    fireEvent.click(screen.getByText('500'))
    expect(localStorage.getItem('rtbflow_dom_group')).toBe('500')
  })

  it('restaura el preset persistido al montar', () => {
    localStorage.setItem('rtbflow_dom_group', '250')
    seedNonEmpty()
    render(<DomTable />)
    const btn = screen.getByText('250')
    // El preset activo tiene fondo no-transparente (destacado)
    expect(btn.style.backgroundColor).not.toBe('transparent')
    expect(btn.style.backgroundColor).not.toBe('')
  })

  it('ignora un valor persistido inválido y usa el default', () => {
    localStorage.setItem('rtbflow_dom_group', 'not-a-number')
    seedNonEmpty()
    render(<DomTable />)
    // Default = 10 activo
    const btn = screen.getByText('10')
    expect(btn.style.backgroundColor).not.toBe('transparent')
  })
})

describe('DomTable — Neural chrome', () => {
  it('highlights the current price row with focus borders while preserving data colours', () => {
    seedNonEmpty()
    render(<DomTable />)
    const price = screen.getByText('50.000,00')
    const row = price.parentElement
    expect(row.getAttribute('style')).toContain('border-top: 2px solid var(--color-focus-ring)')
    expect(row.getAttribute('style')).toContain('border-bottom: 2px solid var(--color-focus-ring)')
    expect(row.getAttribute('style')).toContain('var(--color-surface-3)')
    expect(price).toHaveStyle({ color: '#f59e0b' })
    expect(screen.getByText('BID')).toHaveStyle({ color: '#3b82f6' })
    expect(screen.getByText('ASK')).toHaveStyle({ color: '#f43f5e' })
  })

  it('uses the primary wash for the selected grouping control', () => {
    seedNonEmpty()
    render(<DomTable />)
    expect(screen.getByText('10').getAttribute('style')).toContain('var(--color-primary-wash)')
  })
})

describe('DomTable — follow-price toggle', () => {
  it('persiste el estado del toggle en localStorage', () => {
    seedNonEmpty()
    render(<DomTable />)
    const toggle = screen.getByTitle(/Seguir precio/)
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(toggle)
    expect(localStorage.getItem('rtbflow_dom_follow')).toBe('true')
    expect(screen.getByTitle(/Seguir precio/)).toHaveAttribute('aria-pressed', 'true')
  })

  it('restaura follow=ON desde localStorage', () => {
    localStorage.setItem('rtbflow_dom_follow', 'true')
    seedNonEmpty()
    render(<DomTable />)
    expect(screen.getByTitle(/Seguir precio/)).toHaveAttribute('aria-pressed', 'true')
  })
})

describe('DomTable — spread real (FIX C1) + imbalance con data sembrada', () => {
  // FIX C1: dom.bids/asks son ya bucketed a $10 por el backend, así que el
  // spread ya NO se deriva de bestAsk-bestBid del bucket (eso rendía ~$0-10
  // para un spread real sub-dólar). Ahora usa `indicators.depth.dom_spread`
  // — el mismo selector que OBDepthTable.tsx (`s.indicators?.depth`).
  it('renderiza el spread REAL desde indicators.depth.dom_spread', () => {
    useStore.setState({
      connected: true,
      price: { last: 50000 },
      dom: nonEmptyDom,
      indicators: { depth: { dom_spread: 0.4 } },
    })
    render(<DomTable />)
    expect(screen.getByText('Spread $0,4')).toBeInTheDocument()
  })

  it('renderiza "—" cuando dom_spread está ausente/null', () => {
    useStore.setState({
      connected: true,
      price: { last: 50000 },
      dom: nonEmptyDom,
      indicators: { depth: {} },
    })
    render(<DomTable />)
    expect(screen.getByTitle('Spread real (indicators.depth.dom_spread)')).toHaveTextContent('—')
  })

  it('renderiza la barra de imbalance', () => {
    seedNonEmpty()
    render(<DomTable />)
    expect(screen.getByTitle(/Imbalance/)).toBeInTheDocument()
  })
})

describe('DomTable — FIX W1 highlight simétrico (innermost row por lado)', () => {
  it('marca la fila ask más interna Y la fila bid más interna como "best"', () => {
    seedNonEmpty()
    const { container } = render(<DomTable />)
    // nonEmptyDom asks (buckets $10, currentPrice 50000): 50010/50020/50030 →
    // sorted high→low display order → innermost (last) = 50010.
    // bids: 49990/49980/49970 → sorted high→low → innermost (first) = 49990.
    const askRows = Array.from(container.querySelectorAll('[title^="Ask "]'))
    const bidRows = Array.from(container.querySelectorAll('[title^="Bid "]'))
    expect(askRows.length).toBeGreaterThan(0)
    expect(bidRows.length).toBeGreaterThan(0)

    const innermostAsk = askRows[askRows.length - 1]
    const innermostBid = bidRows[0]
    expect(innermostAsk.style.boxShadow).toMatch(/inset -3px 0 0/)
    expect(innermostBid.style.boxShadow).toMatch(/inset 3px 0 0/)

    // The rest must NOT be highlighted.
    for (const row of askRows.slice(0, -1)) {
      expect(row.style.boxShadow).toBe('none')
    }
    for (const row of bidRows.slice(1)) {
      expect(row.style.boxShadow).toBe('none')
    }
  })
})

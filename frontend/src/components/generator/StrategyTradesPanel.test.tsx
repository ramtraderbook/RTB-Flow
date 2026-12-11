import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import StrategyTradesPanel from './StrategyTradesPanel'

const api = vi.hoisted(() => ({
  setFilters: vi.fn(),
  reload: vi.fn(),
}))

vi.mock('./VirtualizedTradesTable', () => ({
  default: () => <div data-testid="trades-table" />,
}))
vi.mock('./TradeDetailDrawer', () => ({ default: () => null }))

vi.mock('../../hooks/useStrategyTrades', () => ({
  default: () => ({
    trades: [{ id: 1 }],
    total: 12,
    stats: {
      win_rate: 60,
      wins: 6,
      losses: 4,
      breakevens: 2,
      total_pnl_net: 12.5,
      avg_pnl_net: -1.25,
      best_trade_pnl: 8,
      worst_trade_pnl: -3,
      total_trades: 12,
      avg_duration_seconds: 90,
      exit_reasons: { stop_loss: 1 },
      by_market_mode: { RANGE: 1 },
    },
    loading: false,
    error: null,
    hasMore: false,
    filters: { pnl_filter: '', direction: '', market_mode: '', exit_reason: '', is_partial: '' },
    setFilters: api.setFilters,
    sort: { field: 'trade_idx', order: 'asc' },
    setSort: vi.fn(),
    loadMore: vi.fn(),
    reload: api.reload,
  }),
}))

function relLum(rgb: [number, number, number]): number {
  const lin = (channel: number) => {
    const c = channel / 255
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  }
  const [r, g, b] = rgb.map(lin)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function parseColor(input: string): [number, number, number] {
  const hex = input.trim().match(/^#([0-9a-f]{6})$/i)
  if (hex) {
    const n = hex[1]
    return [parseInt(n.slice(0, 2), 16), parseInt(n.slice(2, 4), 16), parseInt(n.slice(4, 6), 16)]
  }
  const rgb = input.match(/rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/i)
  if (!rgb) throw new Error(`unparsed color ${input}`)
  return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])]
}

function contrast(fg: string, bg: string): number {
  const a = relLum(parseColor(fg))
  const b = relLum(parseColor(bg))
  const [hi, lo] = a > b ? [a, b] : [b, a]
  return (hi + 0.05) / (lo + 0.05)
}

function renderPanel() {
  return render(<StrategyTradesPanel strategyId={7} strategyName="Alpha" onClose={vi.fn()} />)
}

describe('StrategyTradesPanel compact controls', () => {
  it('gives the four filters Spanish accessible names', () => {
    renderPanel()
    expect(screen.getByRole('combobox', { name: 'Dirección' })).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Modo de mercado' })).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Razón de salida' })).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Parciales' })).toBeInTheDocument()
  })

  it('keeps trade-detail chrome at least 4.5:1 on navy', () => {
    renderPanel()
    const colored = [...document.querySelectorAll('.gen-trades-detail *')].filter(
      (el): el is HTMLElement => el instanceof HTMLElement && el.style.color !== '',
    )
    expect(colored.length).toBeGreaterThan(0)
    for (const el of colored) {
      expect(contrast(el.style.color, '#0B1026')).toBeGreaterThanOrEqual(4.5)
      expect(contrast(el.style.color, '#121A3A')).toBeGreaterThanOrEqual(4.5)
    }
    expect(parseColor(screen.getByText(/Alpha/).style.color)).not.toEqual([107, 114, 128])
    expect(parseColor(screen.getByRole('button', { name: '✕ Cerrar' }).style.color)).not.toEqual([107, 114, 128])
  })

  it('packs the opened trade-detail controls', () => {
    renderPanel()
    expect(document.querySelector('.gen-trades-detail')).toHaveStyle({ gap: '4px', padding: '8px 10px' })
    expect(screen.getByText('WIN RATE').parentElement).toHaveStyle({ padding: '4px 6px' })
    expect(screen.getByRole('combobox', { name: 'Dirección' }).parentElement).toHaveStyle({ gap: '4px' })
  })

  it('shows a keyboard focus ring on the trade-detail controls', () => {
    renderPanel()
    const css = [...document.querySelectorAll('style')].map((node) => node.textContent).join('\n')
    expect(css).toContain('.gen-trades-detail :is(button,select):focus-visible')
    expect(css).toContain('#C4B5FD')
  })
})

describe('StrategyTradesPanel preserved contracts', () => {
  it('keeps filter labels, options, and the same filter payloads', () => {
    renderPanel()
    for (const label of ['All', 'Wins', 'Losses', 'Breakeven', 'Limpiar filtros', '↺ Recargar', '✕ Cerrar']) {
      expect(screen.getByRole('button', { name: label })).toBeInTheDocument()
    }
    for (const option of ['Todas las dir.', 'LONG', 'SHORT', 'Todos los modos', 'RANGE', 'Todas las salidas', 'stop_loss', 'Completos + parciales', 'Solo completos', 'Solo parciales']) {
      expect(screen.getByRole('option', { name: option })).toBeInTheDocument()
    }
    fireEvent.click(screen.getByRole('button', { name: 'Wins' }))
    expect(api.setFilters).toHaveBeenCalledWith({ pnl_filter: 'win' })
    fireEvent.change(screen.getByDisplayValue('Todas las dir.'), { target: { value: 'LONG' } })
    expect(api.setFilters).toHaveBeenCalledWith({ direction: 'LONG' })
    fireEvent.click(screen.getByRole('button', { name: 'Limpiar filtros' }))
    expect(api.setFilters).toHaveBeenCalledWith({
      pnl_filter: '', exit_reason: '', direction: '', market_mode: '', is_partial: '',
    })
  })

  it('keeps the global stats copy and the same formatted numbers and semantic colors', () => {
    const onClose = vi.fn()
    render(<StrategyTradesPanel strategyId={7} strategyName="Alpha" onClose={onClose} />)
    expect(screen.getByText('Operaciones cerradas')).toBeInTheDocument()
    expect(screen.getByText(/Estadísticas globales de la estrategia — no reflejan el filtro activo/)).toBeInTheDocument()
    expect(screen.getByText('60,0%')).toHaveStyle({ color: '#22c55e' })
    expect(screen.getByText('+12,50')).toHaveStyle({ color: '#22c55e' })
    expect(screen.getByText('-1,25')).toHaveStyle({ color: '#ef4444' })
    expect(screen.getByText('+8,00')).toHaveStyle({ color: '#22c55e' })
    expect(screen.getByText('-3,00')).toHaveStyle({ color: '#ef4444' })
    expect(screen.getByText('6W / 4L / 2BE')).toBeInTheDocument()
    expect(screen.getByText('Dur. media: 1m 30s')).toBeInTheDocument()
    expect(screen.getByText('12 trades')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '↺ Recargar' }))
    expect(api.reload).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: '✕ Cerrar' }))
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})

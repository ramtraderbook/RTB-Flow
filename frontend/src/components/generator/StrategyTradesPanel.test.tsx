import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import StrategyTradesPanel from './StrategyTradesPanel'

const api = vi.hoisted(() => {
  const setFilters = vi.fn()
  const reload = vi.fn()
  const populated = {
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
    error: null as string | null,
    hasMore: false,
    filters: { pnl_filter: '', direction: '', market_mode: '', exit_reason: '', is_partial: '' },
    setFilters,
    sort: { field: 'trade_idx', order: 'asc' as const },
    setSort: vi.fn(),
    loadMore: vi.fn(),
    reload,
  }
  return { setFilters, reload, populated, current: populated }
})

vi.mock('./VirtualizedTradesTable', () => ({
  default: () => <div data-testid="trades-table" />,
}))
vi.mock('./TradeDetailDrawer', () => ({ default: () => null }))

vi.mock('../../hooks/useStrategyTrades', () => ({
  default: () => api.current,
}))

const emptyStats = {
  win_rate: 0,
  wins: 0,
  losses: 0,
  breakevens: 0,
  total_pnl_net: 0,
  avg_pnl_net: 0,
  best_trade_pnl: 0,
  worst_trade_pnl: 0,
  total_trades: 0,
  avg_duration_seconds: 0,
  exit_reasons: {},
  by_market_mode: {},
}

beforeEach(() => {
  api.current = api.populated
  api.setFilters.mockClear()
  api.reload.mockClear()
})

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

describe('StrategyTradesPanel missing historical breakdown', () => {
  it('shows Sin desglose instead of zero KPIs when unfiltered stats and rows are empty', () => {
    api.current = {
      ...api.populated,
      trades: [],
      total: 0,
      stats: emptyStats,
      filters: { ...api.populated.filters },
    }
    renderPanel()
    expect(screen.getByRole('status', { name: 'Sin desglose' })).toBeInTheDocument()
    expect(screen.queryByText('0,0%')).not.toBeInTheDocument()
    expect(screen.queryByText('+0,00')).not.toBeInTheDocument()
    expect(screen.queryByText('0 trades')).not.toBeInTheDocument()
    expect(screen.queryByText('0W / 0L / 0BE')).not.toBeInTheDocument()
    expect(screen.queryByTestId('trades-table')).not.toBeInTheDocument()
    expect(screen.queryByText('No hay trades para los filtros seleccionados.')).not.toBeInTheDocument()
  })

  it('keeps real zero KPIs when the dataset has trades', () => {
    api.current = {
      ...api.populated,
      trades: [{ id: 1 }, { id: 2 }, { id: 3 }, { id: 4 }],
      total: 4,
      stats: {
        ...emptyStats,
        losses: 4,
        total_trades: 4,
        exit_reasons: { stop_loss: 4 },
        by_market_mode: { RANGE: 4 },
      },
    }
    renderPanel()
    expect(screen.queryByRole('status', { name: 'Sin desglose' })).not.toBeInTheDocument()
    expect(screen.getByText('0,0%')).toBeInTheDocument()
    expect(screen.getAllByText('+0,00').length).toBeGreaterThan(0)
    expect(screen.getByText('4 trades')).toBeInTheDocument()
    expect(screen.getByTestId('trades-table')).toBeInTheDocument()
  })

  it('keeps global stats when a filter returns an empty list', () => {
    api.current = {
      ...api.populated,
      trades: [],
      total: 0,
      filters: { ...api.populated.filters, pnl_filter: 'win' },
    }
    renderPanel()
    expect(screen.queryByRole('status', { name: 'Sin desglose' })).not.toBeInTheDocument()
    expect(screen.getByText('60,0%')).toBeInTheDocument()
    expect(screen.getByText('+12,50')).toBeInTheDocument()
    expect(screen.getByText('0 trades')).toBeInTheDocument()
    expect(screen.getByTestId('trades-table')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Wins' })).toBeInTheDocument()
  })

  it('still says Sin desglose if a filter is applied to an empty unfiltered dataset', () => {
    api.current = {
      ...api.populated,
      trades: [],
      total: 0,
      stats: emptyStats,
      filters: { ...api.populated.filters, pnl_filter: 'loss' },
    }
    renderPanel()
    expect(screen.getByRole('status', { name: 'Sin desglose' })).toBeInTheDocument()
    expect(screen.queryByText('0,0%')).not.toBeInTheDocument()
    expect(screen.queryByText('+0,00')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Losses' })).toBeInTheDocument()
  })
})

describe('StrategyTradesPanel loading and errors stay intact', () => {
  it('keeps the loading copy and does not invent Sin desglose before stats arrive', () => {
    api.current = {
      ...api.populated,
      trades: [],
      total: 0,
      stats: null,
      loading: true,
    }
    renderPanel()
    expect(screen.getByText('Cargando estadísticas...')).toBeInTheDocument()
    expect(screen.getByText('Cargando trades...')).toBeInTheDocument()
    expect(screen.queryByRole('status', { name: 'Sin desglose' })).not.toBeInTheDocument()
    expect(screen.queryByText('0,0%')).not.toBeInTheDocument()
  })

  it('keeps the error banner when the trades request fails', () => {
    api.current = {
      ...api.populated,
      error: 'Estrategia no encontrada.',
    }
    renderPanel()
    expect(screen.getByText('Estrategia no encontrada.')).toBeInTheDocument()
    expect(screen.getByText('60,0%')).toBeInTheDocument()
    expect(screen.queryByTestId('trades-table')).not.toBeInTheDocument()
  })
})

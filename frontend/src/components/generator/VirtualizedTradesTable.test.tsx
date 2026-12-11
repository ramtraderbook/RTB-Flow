import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import VirtualizedTradesTable from './VirtualizedTradesTable'

vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: (options: { count: number }) => ({
    getTotalSize: () => options.count * 28,
    getVirtualItems: () => Array.from({ length: options.count }, (_, index) => ({
      index,
      start: index * 28,
      size: 28,
      key: index,
    })),
    measureElement: () => {},
  }),
}))

const win = {
  id: 1,
  trade_idx: 7,
  direction: 'LONG',
  entry_time: '2026-03-12T14:32:18Z',
  entry_price: 95432.5,
  exit_time: '2026-03-12T14:33:48Z',
  exit_price: 95400,
  duration_seconds: 90,
  pnl_net: 12.5,
  pnl_pct: 1.25,
  exit_reason: 'take_profit_1',
}
const loss = {
  id: 2,
  trade_idx: 8,
  direction: 'SHORT',
  entry_time: '2026-03-12T15:00:00Z',
  entry_price: 95000,
  exit_time: '2026-03-12T15:05:00Z',
  exit_price: 95100,
  duration_seconds: 300,
  pnl_net: -3.5,
  pnl_pct: -0.4,
  exit_reason: 'stop_loss',
}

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

function renderTable(overrides: Record<string, unknown> = {}) {
  const props = {
    trades: [win, loss],
    total: 2,
    loading: false,
    hasMore: false,
    sort: { field: 'entry_time', order: 'desc' as const },
    setSort: vi.fn(),
    loadMore: vi.fn(),
    onSelectTrade: vi.fn(),
    ...overrides,
  }
  render(<VirtualizedTradesTable {...props} />)
  return props
}

describe('VirtualizedTradesTable keyboard and density', () => {
  it('activates sort and rows with Enter, Space, and focus', async () => {
    const user = userEvent.setup()
    const props = renderTable()
    const entrada = screen.getByRole('button', { name: 'ENTRADA, orden descendente' })
    entrada.focus()
    expect(entrada).toHaveFocus()
    await user.keyboard('{Enter}')
    await user.keyboard(' ')
    expect(props.setSort).toHaveBeenCalledTimes(2)
    expect(props.setSort).toHaveBeenCalledWith('entry_time')

    const row = screen.getByRole('button', { name: 'Abrir operación 7' })
    row.focus()
    expect(row).toHaveFocus()
    fireEvent.keyDown(row, { key: 'Enter' })
    fireEvent.keyDown(row, { key: ' ' })
    expect(props.onSelectTrade).toHaveBeenCalledTimes(2)
    expect(props.onSelectTrade).toHaveBeenCalledWith(win)
  })

  it('announces sort direction in Spanish without aria-sort on buttons', () => {
    renderTable()
    expect(screen.getByRole('button', { name: 'ENTRADA, orden descendente' })).toHaveAttribute('type', 'button')
    expect(screen.getByRole('button', { name: 'SALIDA, sin ordenar' })).toBeInTheDocument()
    expect(document.querySelectorAll('[aria-sort]')).toHaveLength(0)
    expect(document.querySelectorAll('button[aria-sort]')).toHaveLength(0)
    renderTable({ sort: { field: 'pnl_net', order: 'asc' } })
    expect(screen.getByRole('button', { name: 'PnL NETO, orden ascendente' })).toBeInTheDocument()
  })

  it('keeps header and index chrome at least 4.5:1 on navy', () => {
    renderTable()
    const colored = [...document.querySelectorAll('.gen-trades-table *')].filter(
      (el): el is HTMLElement => el instanceof HTMLElement && el.style.color !== '',
    )
    expect(colored.length).toBeGreaterThan(0)
    for (const el of colored) {
      expect(contrast(el.style.color, '#0B1026')).toBeGreaterThanOrEqual(4.5)
      expect(contrast(el.style.color, '#121A3A')).toBeGreaterThanOrEqual(4.5)
    }
  })

  it('uses a compact row and a capped scroll viewport', () => {
    renderTable()
    expect(screen.getByText('LONG').parentElement?.parentElement).toHaveStyle({ height: '28px' })
    const scroll = [...document.querySelectorAll('div')].find((el) => el.style.overflowY === 'auto')
    expect(scroll).toHaveStyle({ maxHeight: '264px' })
    expect(scroll).not.toHaveStyle({ height: '600px' })
  })

  it('exposes a visible keyboard focus ring', () => {
    renderTable()
    const css = [...document.querySelectorAll('style')].map((node) => node.textContent).join('\n')
    expect(css).toContain('.gen-trades-table :is(button,[role="button"]):focus-visible')
    expect(css).toContain('#C4B5FD')
  })
})

describe('VirtualizedTradesTable preserved contracts', () => {
  it('keeps labels, formatted numbers, semantic colors, and pointer activation', () => {
    const props = renderTable()
    for (const label of ['#', 'DIR', 'ENTRADA', 'ENTRY $', 'SALIDA', 'EXIT $', 'DUR', 'PnL NETO', 'PnL %', 'RAZÓN SALIDA']) {
      expect(screen.getByText(label)).toBeInTheDocument()
    }
    expect(screen.getByText('+12,50')).toHaveStyle({ color: '#22c55e' })
    expect(screen.getByText('+1,25%')).toHaveStyle({ color: '#22c55e' })
    expect(screen.getByText('-3,50')).toHaveStyle({ color: '#ef4444' })
    expect(screen.getByText('-0,40%')).toHaveStyle({ color: '#ef4444' })
    expect(screen.getByText('$95.432,50')).toBeInTheDocument()
    expect(screen.getByText('1m 30s')).toBeInTheDocument()
    expect(screen.getByText('take_profit_1')).toHaveStyle({ color: '#22c55e' })
    expect(screen.getByText('stop_loss')).toHaveStyle({ color: '#ef4444' })
    expect(screen.getByText('LONG')).toHaveStyle({ color: '#22c55e' })
    expect(screen.getByText('SHORT')).toHaveStyle({ color: '#ef4444' })
    expect(screen.getByText('ENTRADA').parentElement?.textContent).toContain('▼')
    expect(screen.getByText('2 de 2 trades')).toBeInTheDocument()
    fireEvent.click(screen.getByText('ENTRADA'))
    expect(props.setSort).toHaveBeenCalledWith('entry_time')
    fireEvent.click(screen.getByText('LONG'))
    expect(props.onSelectTrade).toHaveBeenCalledWith(expect.objectContaining({ trade_idx: 7, pnl_net: 12.5 }))
    expect(screen.getByText('DIR').closest('button')).toBeNull()
  })

  it('keeps the empty-filter message and non-activatable rows without a selector', () => {
    renderTable({ trades: [], loading: false, onSelectTrade: undefined })
    expect(screen.getByText('No hay trades para los filtros seleccionados.')).toBeInTheDocument()
    renderTable({ onSelectTrade: undefined })
    expect(screen.queryByRole('button', { name: /Abrir operación/ })).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('LONG'))
  })
})

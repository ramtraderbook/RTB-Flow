import { cloneElement, type ReactElement } from 'react'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { beforeAll, expect, it, vi } from 'vitest'
import LLMReasoningPanel from './LLMReasoningPanel'

vi.mock('recharts', async () => {
  const actual = await vi.importActual<typeof import('recharts')>('recharts')
  return {
    ...actual,
    ResponsiveContainer: ({ children }: { children: ReactElement<{ width?: number; height?: number }> }) => (
      <div style={{ width: 500, height: 180 }}>{cloneElement(children, { width: 500, height: 180 })}</div>
    ),
  }
})

beforeAll(() => {
  HTMLElement.prototype.getBoundingClientRect = () => ({
    width: 500, height: 180, top: 0, left: 0, bottom: 180, right: 500, x: 0, y: 0, toJSON() { return {} },
  })
})

const T0 = Date.parse('2026-03-15T12:00:00.000Z')
const EQUITIES = [1000, 1012.5, 995.25, 1001.64]
const HOVER_X = [80, 200, 348, 470]
const SAME_DAY = EQUITIES.map((equity, i) => ({
  timestamp: T0 + i * 5 * 60 * 1000,
  equity,
  ...(i === 1 ? { drawdown_pct: -1.2, pnl_net: 12.5 } : {}),
  ...(i === 2 ? { drawdown_pct: null, pnl_net: null } : {}),
}))

function iteration(curve: Array<Record<string, unknown>>) {
  return {
    strategy_name: 'Alpha',
    iteration: 3,
    direction: 'LONG',
    equity_curve_json: curve,
    exit_reasons_json: {},
  }
}

function shortDay(ms: number, timeZone = 'UTC') {
  return new Date(ms).toLocaleDateString('es-AR', { month: '2-digit', day: '2-digit', timeZone })
}

async function hoverChart(clientX: number) {
  const surface = document.querySelector('.recharts-wrapper') as HTMLElement
  fireEvent.mouseMove(surface, { clientX, clientY: 80 })
  await act(async () => {
    await new Promise((resolve) => requestAnimationFrame(resolve))
  })
}

function axisTicks(root: ParentNode = document) {
  return [...root.querySelectorAll('text')]
    .map((node) => node.textContent ?? '')
    .filter((text) => text && !text.startsWith('$'))
}

function tooltip() {
  const tip = document.querySelector('.recharts-tooltip-wrapper')
  expect(tip).not.toBeNull()
  return tip as HTMLElement
}

it('distinguishes same-day equity points by instant instead of the shared day label', async () => {
  render(<LLMReasoningPanel iteration={iteration(SAME_DAY)} />)
  const ticks = axisTicks(screen.getByRole('region', { name: 'Curva de equity' }))
  expect(ticks.length).toBeGreaterThan(0)
  expect(ticks.every((tick) => tick === shortDay(T0))).toBe(true)
  expect(shortDay(T0)).not.toMatch(/\d{2}:\d{2}|UTC/)

  const clocks = ['12:00 UTC', '12:05 UTC', '12:10 UTC', '12:15 UTC']
  const formatted = ['$1.000,00', '$1.012,50', '$995,25', '$1.001,64']
  for (let i = 0; i < HOVER_X.length; i += 1) {
    await hoverChart(HOVER_X[i])
    const tip = tooltip()
    expect(tip).toHaveTextContent(formatted[i])
    expect(tip).not.toHaveTextContent(formatted[(i + 1) % formatted.length])
    expect(tip).toHaveTextContent('15/03/2026')
    expect(tip).toHaveTextContent(clocks[i])
  }

  await hoverChart(HOVER_X[1])
  expect(tooltip()).toHaveTextContent('DD: -1,2%')
  expect(tooltip()).toHaveTextContent('PnL: 12,50')
  await hoverChart(HOVER_X[2])
  expect(tooltip()).not.toHaveTextContent('DD:')
  expect(tooltip()).not.toHaveTextContent('PnL:')
})

it('keeps distinct day labels and equity when points fall on separate dates', async () => {
  const first = Date.parse('2026-03-15T12:00:00.000Z')
  const second = Date.parse('2026-03-16T12:00:00.000Z')
  render(<LLMReasoningPanel iteration={iteration([
    { timestamp: first, equity: 1000 },
    { timestamp: second, equity: 1100.5 },
  ])} />)
  const ticks = axisTicks()
  expect(ticks.length).toBeGreaterThan(0)
  expect(ticks.every((tick) => tick === shortDay(first) || tick === shortDay(second))).toBe(true)
  expect(ticks.every((tick) => !/\d{2}:\d{2}|UTC/.test(tick))).toBe(true)
  await hoverChart(HOVER_X[3])
  expect(tooltip()).toHaveTextContent('$1.100,50')
  expect(tooltip()).toHaveTextContent('16/03/2026')
  expect(tooltip()).toHaveTextContent('12:00 UTC')
})

it('labels the short axis with the UTC date across a UTC-5 midnight', () => {
  const previousTz = process.env.TZ
  process.env.TZ = 'America/Bogota'
  const midnight = Date.parse('2026-02-01T00:00:00.000Z')
  try {
    render(<LLMReasoningPanel iteration={iteration([0, 5, 10, 15].map((minutes) => ({
      timestamp: midnight + minutes * 60 * 1000,
      equity: 1000 + minutes,
    })))} />)
    const ticks = axisTicks(screen.getByRole('region', { name: 'Curva de equity' }))
    const utcDay = shortDay(midnight)
    const utcMinus5Day = shortDay(midnight, 'America/Bogota')
    expect(utcDay).not.toBe(utcMinus5Day)
    expect(ticks.length).toBeGreaterThan(0)
    expect(ticks.every((tick) => tick === utcDay)).toBe(true)
    expect(ticks).not.toContain(utcMinus5Day)
    expect(ticks.every((tick) => !/\d{2}:\d{2}|UTC/.test(tick) && tick.length <= 5)).toBe(true)
  } finally {
    if (previousTz === undefined) delete process.env.TZ
    else process.env.TZ = previousTz
  }
})

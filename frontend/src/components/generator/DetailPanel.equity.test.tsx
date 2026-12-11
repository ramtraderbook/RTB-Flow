import { cloneElement, type ReactElement } from 'react'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { beforeAll, expect, it, vi } from 'vitest'
import DetailPanel from './DetailPanel'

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
const HOVER_X = [80, 200, 348, 470]
const SAME_DAY = [1000, 1012.5, 995.25, 1001.64].map((equity, i) => ({
  timestamp: T0 + i * 5 * 60 * 1000,
  equity,
  ...(i === 1 ? { drawdown_pct: -1.2, pnl_net: 12.5 } : {}),
  ...(i === 2 ? { drawdown_pct: null, pnl_net: null } : {}),
}))

function strategy(curve: Array<Record<string, unknown>>) {
  return {
    id: 7,
    strategy_name: 'Alpha',
    direction: 'LONG',
    result_class: 'VALIDATED',
    equity_curve_json: curve,
    fitness_json: {},
  }
}

async function hoverChart(clientX: number) {
  const surface = document.querySelector('.recharts-wrapper') as HTMLElement
  fireEvent.mouseMove(surface, { clientX, clientY: 80 })
  await act(async () => {
    await new Promise((resolve) => requestAnimationFrame(resolve))
  })
}

function tooltip() {
  return document.querySelector('.recharts-tooltip-wrapper') as HTMLElement
}

it('distinguishes same-day equity points and keeps the signed PnL format', async () => {
  render(<DetailPanel strategy={strategy(SAME_DAY)} onClose={vi.fn()} />)
  const ticks = [...screen.getByRole('region', { name: 'Curva de equity' }).querySelectorAll('text')].map((node) => node.textContent ?? '').filter((text) => text && !text.startsWith('$'))
  expect(ticks.length).toBeGreaterThan(0)
  expect(ticks.every((tick) => !/\d{2}:\d{2}|UTC/.test(tick) && tick.length <= 5)).toBe(true)

  const formatted = ['$1.000,00', '$1.012,50', '$995,25', '$1.001,64']
  for (let i = 0; i < HOVER_X.length; i += 1) {
    await hoverChart(HOVER_X[i])
    expect(tooltip()).toHaveTextContent(formatted[i])
    expect(tooltip()).not.toHaveTextContent(formatted[(i + 1) % formatted.length])
    expect(tooltip()).toHaveTextContent('15/03/2026')
    expect(tooltip()).toHaveTextContent(['12:00 UTC', '12:05 UTC', '12:10 UTC', '12:15 UTC'][i])
  }
  await hoverChart(HOVER_X[1])
  expect(tooltip()).toHaveTextContent('DD: -1,2%')
  expect(tooltip()).toHaveTextContent('PnL: +12,50')
  await hoverChart(HOVER_X[2])
  expect(tooltip()).not.toHaveTextContent('DD:')
  expect(tooltip()).not.toHaveTextContent('PnL:')
})

it('labels the short axis with the UTC date across a UTC-5 midnight', () => {
  const previousTz = process.env.TZ
  process.env.TZ = 'America/Bogota'
  const midnight = Date.parse('2026-02-01T00:00:00.000Z')
  const shortDay = (timeZone: string) => new Date(midnight).toLocaleDateString('es-AR', { month: '2-digit', day: '2-digit', timeZone })
  try {
    render(<DetailPanel strategy={strategy([0, 5, 10, 15].map((minutes) => ({
      timestamp: midnight + minutes * 60 * 1000,
      equity: 1000 + minutes,
    })))} onClose={vi.fn()} />)
    const ticks = [...screen.getByRole('region', { name: 'Curva de equity' }).querySelectorAll('text')].map((node) => node.textContent ?? '').filter((text) => text && !text.startsWith('$'))
    const utcDay = shortDay('UTC')
    const utcMinus5Day = shortDay('America/Bogota')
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

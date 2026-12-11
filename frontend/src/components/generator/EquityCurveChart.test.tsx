import { cloneElement, type ReactElement } from 'react'
import { act, fireEvent, render } from '@testing-library/react'
import { beforeAll, expect, it, vi } from 'vitest'
import EquityCurveChart from './EquityCurveChart'

vi.mock('recharts', async () => {
  const actual = await vi.importActual<typeof import('recharts')>('recharts')
  return {
    ...actual,
    ResponsiveContainer: ({ children }: { children: ReactElement<{ width?: number; height?: number }> }) => (
      <div style={{ width: 500, height: 280 }}>{cloneElement(children, { width: 500, height: 280 })}</div>
    ),
  }
})

beforeAll(() => {
  HTMLElement.prototype.getBoundingClientRect = () => ({
    width: 500, height: 280, top: 0, left: 0, bottom: 280, right: 500, x: 0, y: 0, toJSON() { return {} },
  })
})

const T0 = Date.parse('2026-03-15T12:00:00.000Z')
const CURVE = [1000, 1012.5, 995.25, 1001.64].map((equity, i) => [T0 + i * 5 * 60 * 1000, equity])
const HOVER_X = [90, 210, 330, 450]

async function hoverChart(clientX: number) {
  const surface = document.querySelector('.recharts-wrapper') as HTMLElement
  fireEvent.mouseMove(surface, { clientX, clientY: 120 })
  await act(async () => {
    await new Promise((resolve) => requestAnimationFrame(resolve))
  })
}

it('does not collapse same-day trade equity points onto the first price', async () => {
  render(<EquityCurveChart curve={CURVE} />)
  const seen = []
  for (const x of HOVER_X) {
    await hoverChart(x)
    seen.push(document.querySelector('.recharts-tooltip-wrapper')?.textContent ?? '')
  }
  expect(seen[0]).toContain('$1.000,00')
  expect(seen[1]).toContain('$1.012,50')
  expect(seen[2]).toContain('$995,25')
  expect(seen[3]).toContain('$1.001,64')
  expect(new Set(seen).size).toBe(4)
})

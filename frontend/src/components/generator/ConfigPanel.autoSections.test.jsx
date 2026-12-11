import { afterEach, it, expect, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'
const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })
function show() { vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) }))); render(<ConfigPanel mode="auto" />) }
it.each([
  ['Universo de indicadores', 'Order Flow'], ['Dirección y mercado', 'LONG'],
  ['Salidas', 'SL mínimo AUTO'], ['Tamaño de posición', 'Monto fijo (USD)'],
  ['Generación', 'Máximo estrategias AUTO'], ['Backtest y capital', 'Fecha desde AUTO'],
])('%s contiene sus controles', (section, control) => {
  show(); expect(within(screen.getByRole('region', { name: section })).getByLabelText(control)).toBeInTheDocument()
})
it('filtros desplegables y notificación sonora', () => {
  show(); const filters = screen.getByRole('region', { name: 'Filtros de fitness' })
  fireEvent.click(within(filters).getByRole('button', { name: /FILTROS DE FITNESS/ }))
  expect(within(filters).getByLabelText('PF mínimo AUTO')).toBeInTheDocument()
  expect(within(screen.getByRole('region', { name: 'Notificación sonora' })).getByRole('button', { name: 'PROBAR' })).toBeInTheDocument()
})
function contrastOnDeep(color) {
  const match = color.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/)
  if (!match) throw new Error(`unreadable color ${color}`)
  const lin = (channel) => { const c = channel / 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4 }
  const L = (r, g, b) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
  const fg = L(+match[1], +match[2], +match[3])
  const bg = L(18, 26, 58)
  return (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05)
}

it('etiquetas AUTO habilitadas superan 4.5:1 en texto pequeño', () => {
  show()
  const label = screen.getByText('SL MIN %')
  expect(Number.parseFloat(label.style.fontSize)).toBeLessThan(18)
  expect(contrastOnDeep(label.style.color)).toBeGreaterThanOrEqual(4.5)
  expect(screen.getByLabelText('SL mínimo AUTO').style.outline).not.toBe('none')
})

const NAVY = [11, 16, 38]

function contrastOn(color, background) {
  const match = String(color).match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/)
  if (!match) throw new Error(`unreadable color ${color}`)
  const lin = (channel) => { const c = channel / 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4 }
  const L = (r, g, b) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
  const fg = L(+match[1], +match[2], +match[3])
  const bg = L(...background)
  return (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05)
}

it('dirección no seleccionada y el expansor superan 4.5:1 en navy', () => {
  show()
  const market = screen.getByRole('region', { name: 'Dirección y mercado' })
  for (const name of ['SHORT', 'BOTH']) {
    const label = within(market).getByText(name)
    expect(Number.parseFloat(label.style.fontSize)).toBeLessThan(18)
    expect(contrastOn(label.style.color, NAVY)).toBeGreaterThanOrEqual(4.5)
    expect(contrastOnDeep(label.style.color)).toBeGreaterThanOrEqual(4.5)
  }
  const expander = within(screen.getByRole('region', { name: 'Filtros de fitness' })).getByRole('button', { name: /FILTROS DE FITNESS/ })
  expect(Number.parseFloat(expander.style.fontSize)).toBeLessThan(18)
  expect(contrastOn(expander.style.color, NAVY)).toBeGreaterThanOrEqual(4.5)
  expect(contrastOnDeep(expander.style.color)).toBeGreaterThanOrEqual(4.5)
})

it('revisión AUTO muestra configuración sin afirmar verificación', () => {
  show(); const review = screen.getByRole('complementary', { name: 'Revisión previa' })
  expect(within(review).getByText(/sin verificación previa en AUTO/i)).toBeInTheDocument()
  const { config } = useGeneratorStore.getState()
  for (const value of [config.date_from, config.date_to, String(config.initial_capital), String(config.combinator.max_strategies)]) expect(review.textContent).toContain(value)
  expect(review.textContent).toMatch(/Cribado Nautilus.*precise/i)
})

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
  for (const name of ['Piso automático de operaciones', 'Mínimo automático por día', 'Máximo de operaciones por día', 'Tramos activos mínimos %', 'Piso PF del Cribado (solo experimentos)', 'PF mínimo AUTO', 'Drawdown máximo AUTO', 'Trades mínimos AUTO', 'Win rate mínimo AUTO', 'Pérdidas consecutivas máximas AUTO', 'Estancamiento máximo AUTO', 'Activar filtro de PnL promedio AUTO', 'PnL promedio mínimo AUTO', 'Taker fee AUTO', 'Maker fee AUTO']) {
    expect(within(filters).getByLabelText(name)).toBeVisible()
  }
  fireEvent.click(within(filters).getByRole('button', { name: /FILTROS DE FITNESS/ }))
  expect(within(filters).queryByLabelText('PF mínimo AUTO')).not.toBeInTheDocument()
  fireEvent.click(within(filters).getByRole('button', { name: /FILTROS DE FITNESS/ }))
  expect(within(filters).getByLabelText('PF mínimo AUTO')).toBeVisible()
  expect(within(screen.getByRole('region', { name: 'Notificación sonora' })).getByRole('button', { name: 'PROBAR' })).toBeInTheDocument()
})
it('lista cambios AUTO y restablece los valores iniciales', () => {
  show()
  fireEvent.click(screen.getByLabelText('BOTH'))
  const review = screen.getByRole('complementary', { name: 'Revisión previa' })
  expect(within(review).getByText(/combinator.direction: LONG → BOTH/)).toBeInTheDocument()
  expect(within(screen.getByRole('region', { name: 'Dirección y mercado' })).getByText('1 cambio')).toBeInTheDocument()
  fireEvent.click(within(review).getByRole('button', { name: /Restablecer valores iniciales/i }))
  expect(screen.getByLabelText('LONG')).toBeChecked()
  expect(within(review).getByText(/Sin cambios/)).toBeInTheDocument()
})
it('Revisar comunica el alcance sin cambiar la habilitación', () => {
  show()
  const review = screen.getByRole('complementary', { name: 'Revisión previa' })
  fireEvent.click(within(review).getByRole('button', { name: 'Revisar' }))
  expect(within(review).getByRole('status')).toHaveTextContent(/sin verificación de caché/i)
  expect(within(review).getByRole('button', { name: 'Lanzar búsqueda AUTO' })).toBeEnabled()
})
it('revisión AUTO muestra configuración sin afirmar verificación', () => {
  show(); const review = screen.getByRole('complementary', { name: 'Revisión previa' })
  expect(within(review).getByText(/sin verificación previa en AUTO/i)).toBeInTheDocument()
  const { config } = useGeneratorStore.getState()
  for (const value of [config.date_from, config.date_to, '1.000', String(config.combinator.max_strategies)]) expect(review.textContent).toContain(value)
  expect(review.textContent).toMatch(/Cribado Nautilus.*precise/i)
})

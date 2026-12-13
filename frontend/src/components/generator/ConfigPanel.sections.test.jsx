import { afterEach, it, expect, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })
function show() {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  render(<ConfigPanel mode="llm" />)
}
it('muestra el brief y sus presets en Hipótesis', () => {
  show()
  const section = screen.getByRole('region', { name: /hipótesis/i })
  expect(within(section).getByLabelText('STRATEGY BRIEF')).toBeInTheDocument()
  const preset = within(section).getByRole('button', { name: 'Preset: reversión' })
  expect(preset).toHaveClass('gen-brief-chip')
  expect(within(section).getByText(/0\/4000/)).toBeInTheDocument()
  fireEvent.click(preset)
  expect(within(section).getByLabelText('STRATEGY BRIEF')).toHaveValue('Investigar reversión a la media en extremos con confirmación de rechazo.')
})
it('muestra dirección, carril y timeframes en Alcance', () => {
  show()
  const section = screen.getByRole('region', { name: /alcance/i })
  for (const name of ['LONG', 'Milestone']) expect(within(section).getByLabelText(name)).toBeInTheDocument()
  expect(within(section).getByText('TIMEFRAMES TRIGGER')).toBeInTheDocument()
  expect(within(section).getByText('TIMEFRAMES CONTEXTO')).toBeInTheDocument()
})
it('agrupa modelo y presupuesto', () => {
  show()
  const section = screen.getByRole('region', { name: /modelo y presupuesto/i })
  expect(within(section).getByLabelText('Proveedor LLM')).toBeInTheDocument()
  expect(within(section).getByLabelText('Modelo LLM')).toBeInTheDocument()
  expect(within(section).getByText('MAX BUDGET USD')).toBeInTheDocument()
})
it('muestra los grupos avanzados en el inspector', () => {
  show()
  const inspector = screen.getByRole('region', { name: 'Inspector de configuración' })
  for (const label of ['Funciones experimentales', 'planner y crítico', 'Memoria y arquetipos', 'Indicadores y módulos', 'Filtros del Cribado', 'Objetivos de fitness', 'Salidas', 'Tamaño de posición', 'Capital y costos', 'Notificación']) {
    expect(within(inspector).getByText(label)).toBeInTheDocument()
  }
})
it('muestra y actualiza las fechas ISO junto a los controles nativos', () => {
  show()
  const section = screen.getByRole('region', { name: /ventana/i })
  const from = within(section).getByLabelText('Fecha desde LLM')
  expect(within(section).getByText(from.value)).toBeVisible()
  fireEvent.change(from, { target: { value: '2025-11-02' } })
  expect(within(section).getByText('2025-11-02')).toBeVisible()
  expect(from).toHaveValue('2025-11-02')
})
it('muestra la barra neutral sin preflight', () => {
  useGeneratorStore.setState({ llmPreflight: null })
  show()
  expect(within(screen.getByRole('region', { name: /ventana/i })).getByText('Se calcula en la revisión previa')).toBeInTheDocument()
})
it('muestra fechas y ventanas del último preflight', () => {
  useGeneratorStore.setState({ llmPreflight: { ready: false, design_window: { date_from: '2026-09-02', date_to: '2026-10-05' }, holdout_window: { date_from: '2026-10-06', date_to: '2026-10-12' } } })
  show()
  const section = screen.getByRole('region', { name: /ventana/i })
  expect(within(section).getByLabelText('Fecha desde LLM')).toBeInTheDocument()
  expect(within(section).getByLabelText('Fecha hasta LLM')).toBeInTheDocument()
  for (const date of ['2026-09-02', '2026-10-05', '2026-10-06', '2026-10-12']) expect(within(section).getByText(new RegExp(date))).toBeInTheDocument()
})

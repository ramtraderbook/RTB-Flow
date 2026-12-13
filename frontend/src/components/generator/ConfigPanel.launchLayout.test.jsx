import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { readFileSync } from 'node:fs'
const theme = readFileSync('src/styles/generator-theme.css', 'utf8')
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.restoreAllMocks(); useGeneratorStore.setState(initial, true) })

describe('tablero LLM', () => {
  it('aprovecha la altura disponible en pantallas de al menos 2200px', () => {
    const wideRules = [...theme.matchAll(/@media\s*\(min-width:\s*2200px\)\s*\{([\s\S]*?)\n\}/g)].map((match) => match[1]).join('\n')
    expect(wideRules).toMatch(/\.gen-board:not\(\.gen-auto-board\)\s*\{[^}]*--launch-small:\s*13px;[^}]*--launch-medium:\s*14px;[^}]*--launch-large:\s*15px;[^}]*--launch-control:\s*34px;[^}]*--launch-gap:\s*10px/)
    expect(wideRules).toMatch(/height:\s*var\(--launch-control\)/)
    expect(wideRules).toMatch(/font-size:\s*var\(--launch-small\)/)
    expect(wideRules).toMatch(/gap:\s*var\(--launch-gap\)/)
    expect(wideRules).not.toMatch(/align-content:\s*(space-between|stretch)/)
  })
  it('cuenta los cambios del presupuesto y los resta al restaurar', () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    useGeneratorStore.setState({ config: structuredClone(initial.config) })
    render(<ConfigPanel mode="llm" />)
    const group = screen.getByRole('region', { name: /modelo y presupuesto/i })
    const budget = within(group).getByTitle(/Límite de gasto/)
    expect(within(group).getByText('0 cambios')).toBeInTheDocument()
    fireEvent.change(budget, { target: { value: '6' } })
    expect(within(group).getByText('1 cambio')).toBeInTheDocument()
    expect(screen.getByText('llm.max_budget_usd: 5 → 6')).toBeInTheDocument()
    fireEvent.change(budget, { target: { value: '5' } })
    expect(within(group).getByText('0 cambios')).toBeInTheDocument()
  })
  it('distribuye alcance, inspector y revisión en columnas', () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    render(<ConfigPanel mode="llm" />)
    const left = screen.getByRole('region', { name: 'Nueva búsqueda' })
    const inspector = screen.getByRole('region', { name: 'Inspector de configuración' })
    expect(within(left).getByLabelText('STRATEGY BRIEF')).toBeInTheDocument()
    expect(within(left).getByLabelText('BOTH')).toBeInTheDocument()
    expect(within(left).getByLabelText('Fecha desde LLM')).toBeInTheDocument()
    expect(within(inspector).getByLabelText('Proveedor LLM')).toBeInTheDocument()
    expect(within(inspector).getByText('Composición obligatoria (operador)')).toBeInTheDocument()
    expect(screen.getByRole('complementary', { name: 'Revisión previa' })).toBeInTheDocument()
  })
})

it('conserva los valores numéricos al ingresar decimales con coma', () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  const config = structuredClone(initial.config)
  config.combinator.sl_range = [0.5, 1.5]
  config.combinator.tp1_range = [1.5, 3]
  config.screening_gates.min_trades_per_day = 0.2
  config.taker_fee = 0.001
  config.llm.max_budget_usd = 6
  useGeneratorStore.setState({ config })
  const view = render(<ConfigPanel mode="auto" />)
  for (const [name, value] of [['SL mínimo AUTO', '0,3'], ['TP1 máximo AUTO', '3,5'], ['Mínimo automático por día', '0,15'], ['Taker fee AUTO', '0,00055']]) {
    fireEvent.change(screen.getByRole('textbox', { name }), { target: { value } })
  }
  expect(useGeneratorStore.getState().config.combinator.sl_range[0]).toBe(0.3)
  expect(useGeneratorStore.getState().config.combinator.tp1_range[1]).toBe(3.5)
  expect(useGeneratorStore.getState().config.screening_gates.min_trades_per_day).toBe(0.15)
  expect(useGeneratorStore.getState().config.taker_fee).toBe(0.00055)
  view.rerender(<ConfigPanel mode="llm" />)
  fireEvent.change(screen.getByRole('textbox', { name: 'MAX BUDGET USD' }), { target: { value: '5' } })
  expect(useGeneratorStore.getState().config.llm.max_budget_usd).toBe(5)
})

describe('resumen AUTO', () => {
  it('identifica cada timeframe con el color de su horizonte', () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    const config = structuredClone(initial.config)
    config.combinator.timeframes = ['1m', '3m', '5m', '15m', '1h', '4h', '1D']
    useGeneratorStore.setState({ config })
    render(<ConfigPanel mode="auto" />)
    const summary = screen.getByRole('region', { name: 'Resumen de la búsqueda' })
    for (const [tf, color] of [['1m', '5m'], ['3m', '5m'], ['5m', '5m'], ['15m', '15m'], ['1h', '1h'], ['4h', '4h'], ['1D', '1d']]) {
      expect(within(summary).getByText(tf)).toHaveStyle({ color: `var(--tf-${color})` })
    }
  })
})

describe('revisión previa', () => {
  it('resume fechas, presupuesto y valores iniciales en LLM', () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    useGeneratorStore.setState({ llmPreflight: null })
    render(<ConfigPanel mode="llm" />)
    const rail = screen.getByRole('complementary', { name: 'Revisión previa' })
    expect(within(rail).getByText(/Rango solicitado/)).toBeInTheDocument()
    expect(within(rail).getAllByText(/Se determina al revisar/i)).toHaveLength(2)
    expect(within(rail).getByText(/Techo de presupuesto/)).toBeInTheDocument()
    expect(within(rail).getByText(/Cambios respecto a los valores iniciales/)).toBeInTheDocument()
  })
  it.each(['auto', 'llm'])('ubica la acción y los requisitos de %s en la revisión', (mode) => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    render(<ConfigPanel mode={mode} />)
    expect(screen.queryByText('Generador de Estrategias')).not.toBeInTheDocument()
    const review = screen.getByRole('complementary', { name: 'Revisión previa' })
    expect(within(review).getByRole('button', { name: mode === 'llm' ? 'Lanzar búsqueda' : 'Lanzar búsqueda AUTO' })).toBeInTheDocument()
    if (mode === 'llm') expect(within(review).getByRole('button', { name: 'Comprobar requisitos' })).toBeInTheDocument()
  })
})

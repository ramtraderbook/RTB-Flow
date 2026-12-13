import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.restoreAllMocks(); useGeneratorStore.setState(initial, true) })

describe('tablero LLM', () => {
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

import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.restoreAllMocks(); useGeneratorStore.setState(initial, true) })

describe('tablero LLM', () => {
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
  it.each(['auto', 'llm'])('ubica la acción y los requisitos de %s en la revisión', (mode) => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    render(<ConfigPanel mode={mode} />)
    expect(screen.queryByText('Generador de Estrategias')).not.toBeInTheDocument()
    const review = screen.getByRole('complementary', { name: 'Revisión previa' })
    expect(within(review).getByRole('button', { name: mode === 'llm' ? 'Lanzar búsqueda' : 'Lanzar búsqueda AUTO' })).toBeInTheDocument()
    if (mode === 'llm') expect(within(review).getByRole('button', { name: 'Comprobar requisitos' })).toBeInTheDocument()
  })
})

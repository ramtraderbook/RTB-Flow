import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.restoreAllMocks(); useGeneratorStore.setState(initial, true) })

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

import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, cleanup, fireEvent } from '@testing-library/react'
import ErrorBoundary from './ErrorBoundary'

function Boom() {
  throw new Error('kaboom')
}

afterEach(cleanup)

describe('ErrorBoundary', () => {
  it('renderiza los hijos cuando no hay error', () => {
    render(
      <ErrorBoundary name="X">
        <div>contenido ok</div>
      </ErrorBoundary>
    )
    expect(screen.getByText('contenido ok')).toBeInTheDocument()
  })

  it('muestra el fallback (con nombre y mensaje) cuando un hijo lanza', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {})
    render(
      <ErrorBoundary name="DOM">
        <Boom />
      </ErrorBoundary>
    )
    expect(screen.getByText(/Panel "DOM" falló/)).toBeInTheDocument()
    expect(screen.getByText(/kaboom/)).toBeInTheDocument()
    spy.mockRestore()
  })

  it('el botón Reintentar limpia el error y re-renderiza los hijos', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {})
    let shouldThrow = true
    function Maybe() {
      if (shouldThrow) throw new Error('kaboom')
      return <div>recuperado</div>
    }
    render(
      <ErrorBoundary name="X">
        <Maybe />
      </ErrorBoundary>
    )
    expect(screen.getByText(/falló/)).toBeInTheDocument()
    shouldThrow = false
    fireEvent.click(screen.getByText('Reintentar'))
    expect(screen.getByText('recuperado')).toBeInTheDocument()
    spy.mockRestore()
  })
})

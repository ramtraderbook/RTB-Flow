import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import ApiErrorBanner from './ApiErrorBanner'

describe('ApiErrorBanner', () => {
  it('renders a 404 banner with the detail', () => {
    render(<ApiErrorBanner error={{ status: 404, detail: 'not found' }} />)
    expect(screen.getByText(/No encontrado \(404\)/)).toBeInTheDocument()
    expect(screen.getByText('not found')).toBeInTheDocument()
  })

  it('renders a 409 ReportIntegrityError banner with the detail', () => {
    render(<ApiErrorBanner error={{ status: 409, detail: 'stage cribado: mismatch' }} />)
    expect(screen.getByText(/ReportIntegrityError/)).toBeInTheDocument()
    expect(screen.getByText('stage cribado: mismatch')).toBeInTheDocument()
  })

  it('renders a 503 banner with the detail', () => {
    render(<ApiErrorBanner error={{ status: 503, detail: 'schema not initialized' }} />)
    expect(screen.getByText(/no inicializado \(503\)/)).toBeInTheDocument()
    expect(screen.getByText('schema not initialized')).toBeInTheDocument()
  })

  it('renders a generic banner for a network failure (status 0)', () => {
    render(<ApiErrorBanner error={{ status: 0, detail: 'network error' }} />)
    expect(screen.getByText('Error de red')).toBeInTheDocument()
    expect(screen.getByText('network error')).toBeInTheDocument()
  })

  // Judgment Day finding D: error.detail is server-composed text (e.g. the
  // 409 ReportIntegrityError message) — must go through the same reserved-
  // window guard as every other server-provided payload. Per the guard's
  // documented scope boundary (finding C), it detects a reserved key when
  // `detail` itself IS (or embeds, at the top level) a JSON object literal
  // — not when the key is buried inside unstructured prose, which is
  // deliberately out of scope (unbounded date-substring matching).
  it('redacts a reserved oos_from/oos_to key smuggled inside a JSON-shaped 409 detail message and shows a visible warning', () => {
    render(
      <ApiErrorBanner
        error={{
          status: 409,
          detail: '{"reason": "mismatch", "oos_from": "2026-07-01", "oos_to": "2026-07-08"}',
        }}
      />,
    )
    expect(screen.queryByText(/2026-07-01/)).not.toBeInTheDocument()
    expect(screen.queryByText(/2026-07-08/)).not.toBeInTheDocument()
    expect(screen.getByText(/clave reservada de la ventana OOS embebida en este mensaje de error/)).toBeInTheDocument()
  })
})

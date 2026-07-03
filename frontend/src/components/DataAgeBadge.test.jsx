/**
 * Tests de regresión para DataAgeBadge — gate de conexión.
 *
 * Contrato fijado: si el WS global (`store.connected`) está caído, el badge
 * NUNCA debe mostrarse "fresco" (verde), incluso si el timestamp local del
 * panel es reciente. Antes del fix, el badge solo miraba la edad del
 * timestamp y podía mostrarse verde con el WS caído.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import DataAgeBadge, { computeFreshnessColor } from './DataAgeBadge'
import useStore from '../hooks/useStore'

describe('computeFreshnessColor — función pura', () => {
  it('connected=false nunca es "fresh" (positive), sin importar la edad', () => {
    const color = computeFreshnessColor({ hasTimestamp: true, connected: false, age: 100 })
    expect(color).not.toBe('var(--color-positive)')
    expect(color).toBe('var(--color-negative)')
  })

  it('connected=true + timestamp reciente → fresh (positive)', () => {
    const color = computeFreshnessColor({ hasTimestamp: true, connected: true, age: 100, freshMs: 5000, staleMs: 30000 })
    expect(color).toBe('var(--color-positive)')
  })

  it('connected=true + timestamp viejo (dentro de staleMs) → stale (warning)', () => {
    const color = computeFreshnessColor({ hasTimestamp: true, connected: true, age: 10000, freshMs: 5000, staleMs: 30000 })
    expect(color).toBe('var(--color-warning)')
  })

  it('connected=true + timestamp muy viejo → negative', () => {
    const color = computeFreshnessColor({ hasTimestamp: true, connected: true, age: 60000, freshMs: 5000, staleMs: 30000 })
    expect(color).toBe('var(--color-negative)')
  })

  it('sin timestamp válido → muted, independientemente de connected', () => {
    const color = computeFreshnessColor({ hasTimestamp: false, connected: true, age: Infinity })
    expect(color).toBe('var(--color-text-muted)')
  })
})

describe('DataAgeBadge — render con WS desconectado', () => {
  it('con connected=false y timestamp reciente, NO muestra estado fresco', () => {
    useStore.setState({ connected: false })
    render(<DataAgeBadge timestamp={Date.now()} />)

    const badge = screen.getByTitle('Desconectado — WS caído')
    expect(badge).toBeInTheDocument()
    expect(badge.style.color).not.toBe('var(--color-positive)')
  })

  it('con connected=true y timestamp reciente, SÍ muestra estado fresco', () => {
    useStore.setState({ connected: true })
    render(<DataAgeBadge timestamp={Date.now()} />)

    const badge = screen.getByTitle(/Última actualización/)
    expect(badge).toBeInTheDocument()
    expect(badge.style.color).toBe('var(--color-positive)')
  })
})

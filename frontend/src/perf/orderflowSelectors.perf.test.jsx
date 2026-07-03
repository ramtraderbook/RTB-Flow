/**
 * Test de regresión de performance — blinda el patrón de selector acotado.
 *
 * Bug medido (judgment-day ronda 2, #8): las tablas de indicadores se
 * suscribían al MÓDULO ENTERO (`useShallow(s => s.indicators.orderflow || {})`),
 * así que re-renderizaban con CUALQUIER cambio del módulo, no solo el campo
 * que muestran. Este test prueba que:
 *   - WIDE  (módulo entero)              → re-renderiza con cambios ajenos.
 *   - NARROW (pickByPrefix acotado)      → NO re-renderiza con cambios ajenos.
 *
 * Si este test se rompe, significa que el patrón acotado dejó de aislar
 * re-renders — hay que investigar antes de tocar cualquier tabla.
 */
import { describe, it, expect } from 'vitest'
import { render, act } from '@testing-library/react'
import { useShallow } from 'zustand/react/shallow'
import useStore from '../hooks/useStore'
import { pickByPrefix } from '../utils/selectors'

function WideProbe({ onRender }) {
  const of = useStore(useShallow((s) => s.indicators?.orderflow || {}))
  onRender(of)
  return null
}

function NarrowProbe({ onRender }) {
  const of = useStore(useShallow((s) => pickByPrefix(s.indicators?.orderflow || {}, ['cvd_'])))
  onRender(of)
  return null
}

describe('orderflow selector — WIDE vs NARROW re-render isolation', () => {
  it('WIDE re-renders on unrelated field changes, NARROW does not', () => {
    // Seed inicial: solo los campos relevantes al test.
    act(() => {
      useStore.setState({
        indicators: {
          ...useStore.getState().indicators,
          orderflow: { cvd_5m: 100, delta_5m: 0 },
        },
      })
    })

    let wideRenderCount = 0
    let narrowRenderCount = 0

    render(<WideProbe onRender={() => { wideRenderCount++ }} />)
    render(<NarrowProbe onRender={() => { narrowRenderCount++ }} />)

    // Reset counters tras el render inicial de montaje.
    wideRenderCount = 0
    narrowRenderCount = 0

    // 50 updates que SOLO tocan delta_5m — cvd_5m nunca cambia.
    // Arranca en 1 (no 0) para no repetir el valor seed (delta_5m: 0), que
    // useShallow vería como "sin cambio" y falsearía el conteo.
    for (let i = 1; i <= 50; i++) {
      act(() => {
        useStore.setState((state) => ({
          indicators: {
            ...state.indicators,
            orderflow: { ...state.indicators.orderflow, delta_5m: i },
          },
        }))
      })
    }

    expect(wideRenderCount).toBe(50)
    expect(narrowRenderCount).toBe(0)
  })
})

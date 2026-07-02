/**
 * useSparklineSampler.js — muestrea indicadores hacia el sparklineStore.
 *
 * Suscripción imperativa a useStore (como useSignalDetector): en cada cambio de
 * indicators, empuja los valores actuales de las claves trackeadas al ring
 * buffer. No re-renderiza App (no usa selectores reactivos).
 *
 * Montaje: llamar una vez en App.jsx.
 */

import { useEffect } from 'react'
import useStore from './useStore'
import useSparklineStore from '../stores/sparklineStore'

export default function useSparklineSampler() {
  useEffect(() => {
    const sample = useSparklineStore.getState().sample
    // Sembrar con el snapshot actual al montar.
    sample(useStore.getState().indicators?.orderflow)

    const unsubscribe = useStore.subscribe((state, prev) => {
      if (state.indicators === prev.indicators) return
      sample(state.indicators?.orderflow)
    })
    return unsubscribe
  }, [])
}

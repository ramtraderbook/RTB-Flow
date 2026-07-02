/**
 * useSparklineSampler.ts — muestrea indicadores hacia el sparklineStore.
 *
 * Suscripción imperativa a useStore (como useSignalDetector): en cada cambio de
 * indicators, empuja los valores actuales de las claves trackeadas al ring
 * buffer. No re-renderiza App (no usa selectores reactivos).
 *
 * Montaje: llamar una vez en App.jsx.
 */

import { useEffect } from 'react'
import useStore from './useStore'
import useSparklineStore, { type Snapshot } from '../stores/sparklineStore'

export default function useSparklineSampler(): void {
  useEffect(() => {
    const sample = useSparklineStore.getState().sample
    const snap = (st: ReturnType<typeof useStore.getState>): Snapshot => ({
      of: st.indicators?.orderflow,
      oi: st.oi,
    })
    // Sembrar con el snapshot actual al montar.
    sample(snap(useStore.getState()))

    // Re-muestrear cuando cambian indicadores O el objeto oi (fuentes distintas).
    const unsubscribe = useStore.subscribe((state, prev) => {
      if (state.indicators === prev.indicators && state.oi === prev.oi) return
      sample(snap(state))
    })
    return unsubscribe
  }, [])
}

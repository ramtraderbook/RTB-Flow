/**
 * useSignalDetector.ts — Hook que detecta edges en el snapshot y los persiste en signalsStore.
 *
 * Lógica:
 *   - Usa useStore.subscribe (imperativo) en lugar de selectores reactivos.
 *     Esto evita que App.jsx re-renderice cuando cambian indicators u oi.
 *   - Solo corre detección cuando indicators u oi realmente cambiaron (referencia).
 *   - Mantiene un ref con el snapshot anterior (prevRef) para comparar edge a edge.
 *   - Itera signalsCatalog; por cada detector, llama extract(curr, prev).
 *   - Si extract retorna un objeto, pushea una señal en signalsStore.
 *   - Debounce de 2 segundos entre detecciones del mismo signalId para evitar floods.
 *   - En modo DEV, loguea cada señal emitida para smoke test.
 *
 * Montaje: llamar una sola vez en App.jsx. No retorna nada (side-effect puro).
 */

import { useEffect, useRef } from 'react'
import useStore from './useStore'
import useSignalsStore from '../stores/signalsStore'
import { signalsCatalog } from '../config/signalsCatalog'

interface Snapshot {
  indicators: {
    general: Record<string, any>
    orderflow: Record<string, any>
  }
  oi: Record<string, any>
}

// Debounce por signalId: mínimo 2 segundos entre señales del mismo id
const DEBOUNCE_MS = 2000

export default function useSignalDetector(): void {
  // Snapshot anterior para comparar edges
  const prevRef = useRef<Snapshot | null>(null)

  // Timestamp de la última emisión por signalId
  const lastEmitRef = useRef<Record<string, number>>({})

  useEffect(() => {
    // pushSignal es una acción estable del store — no crea suscripción reactiva
    const pushSignal = useSignalsStore.getState().push

    const unsubscribe = useStore.subscribe((state, prevState) => {
      // Ignorar cambios puros de price / lastUpdate — solo reaccionar a indicators u oi
      if (state.indicators === prevState.indicators && state.oi === prevState.oi) return

      const { indicators, oi } = state

      // Sin datos aún — esperar hasta que al menos indicators o oi tengan contenido
      if (!indicators && !oi) return

      const currSnap = buildSnapshot({ indicators, oi })
      const prevSnap = prevRef.current

      if (prevSnap !== null) {
        const now = Date.now()

        for (const detector of signalsCatalog as any[]) {
          // Debounce: saltar si se emitió recientemente
          const lastEmit = lastEmitRef.current[detector.id] ?? 0
          if (now - lastEmit < DEBOUNCE_MS) continue

          let result: any = null
          try {
            result = detector.extract(currSnap, prevSnap)
          } catch (err) {
            // Nunca romper el loop por un detector defectuoso
            if (import.meta.env.DEV) {
              console.warn(`[SignalDetector] Error en detector "${detector.id}":`, err)
            }
          }

          if (result) {
            lastEmitRef.current[detector.id] = now

            const signal = {
              id:     detector.id,
              ts:     now,
              level:  detector.level,
              source: detector.source,
              label:  detector.label,
              tf:     detector.tf,
              detail: result.detail ?? '',
            }

            pushSignal(signal)

            if (import.meta.env.DEV) {
              console.log('[Signal]', signal)
            }
          }
        }
      }

      // Actualizar ref al snapshot actual para el próximo ciclo
      prevRef.current = currSnap
    })

    return unsubscribe
  }, [])
}

/**
 * buildSnapshot — Extrae solo los campos que el catálogo necesita del store global.
 * Evita pasar el store completo a los detectores y reduce referencias innecesarias.
 * price se eliminó: ningún detector del catálogo lo consume.
 *
 * Estructura que devuelve:
 *   snap.indicators.general.*
 *   snap.indicators.orderflow.*
 *   snap.oi.*
 */
function buildSnapshot(state: { indicators?: any; oi?: any }): Snapshot {
  return {
    indicators: {
      general:   state.indicators?.general  ?? {},
      orderflow: state.indicators?.orderflow ?? {},
    },
    oi: state.oi ?? {},
  }
}

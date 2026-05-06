/**
 * useSignalDetector.js — Hook que detecta edges en el snapshot y los persiste en signalsStore.
 *
 * Lógica:
 *   - Se suscribe solo a los slices que consume el catálogo.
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

// Debounce por signalId: mínimo 2 segundos entre señales del mismo id
const DEBOUNCE_MS = 2000

export default function useSignalDetector() {
  // Snapshot anterior para comparar edges
  const prevRef = useRef(null)

  // Timestamp de la última emisión por signalId
  const lastEmitRef = useRef({})

  // Selectores específicos: no nos suscribimos al store completo.
  const indicators = useStore((s) => s.indicators)
  const oi = useStore((s) => s.oi)
  const price = useStore((s) => s.price)
  const lastUpdate = useStore((s) => s.lastUpdate)

  const pushSignal = useSignalsStore((s) => s.push)

  useEffect(() => {
    // Sin datos aún
    if (!lastUpdate) return

    // Construir snapshot compacto con las rutas que usa el catálogo
    const currSnap = buildSnapshot({ indicators, oi, price })
    const prevSnap = prevRef.current

    if (prevSnap !== null) {
      const now = Date.now()

      for (const detector of signalsCatalog) {
        // Debounce: saltar si se emitió recientemente
        const lastEmit = lastEmitRef.current[detector.id] ?? 0
        if (now - lastEmit < DEBOUNCE_MS) continue

        let result = null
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
            id:       detector.id,
            ts:       now,
            level:    detector.level,
            source:   detector.source,
            label:    detector.label,
            tf:       detector.tf,
            detail:   result.detail ?? '',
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

  }, [indicators, oi, price, lastUpdate, pushSignal])
}

/**
 * buildSnapshot — Extrae solo los campos que el catálogo necesita del store global.
 * Evita pasar el store completo a los detectores y reduce referencias innecesarias.
 *
 * Estructura que devuelve:
 *   snap.indicators.general.*
 *   snap.indicators.orderflow.*
 *   snap.oi.*
 *   snap.price.last
 */
function buildSnapshot(state) {
  return {
    indicators: {
      general:   state.indicators?.general  ?? {},
      orderflow: state.indicators?.orderflow ?? {},
    },
    oi:    state.oi    ?? {},
    price: state.price ?? {},
  }
}

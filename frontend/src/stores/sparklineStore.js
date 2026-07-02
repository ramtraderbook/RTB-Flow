/**
 * sparklineStore.js — historia rodante (ring buffers) para sparklines en vivo.
 *
 * El backend NO manda series temporales de CVD/Delta (solo el valor actual por
 * TF). Para dibujar un sparkline acumulamos client-side: en cada update de
 * indicadores, el sampler (useSparklineSampler) empuja el valor actual de las
 * claves trackeadas. Consecuencia: el sparkline arranca vacío al cargar la
 * página y muestra la TENDENCIA RECIENTE en vivo (no histórico).
 */

import { create } from 'zustand'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']
const MAX_SAMPLES = 48

// Claves de indicators.orderflow a trackear por TF:
//   cvd_{tf}   → curva acumulada del CVD (tendencia lenta, por naturaleza)
//   delta_{tf} → delta por-barra (se mueve mucho más → sparkline dinámico)
export const TRACKED_KEYS = TIMEFRAMES.flatMap((tf) => [
  `cvd_${tf}`,
  `delta_${tf}`,
])

const useSparklineStore = create((set) => ({
  buffers: {}, // key -> number[]

  /** Empuja el valor actual de cada clave trackeada desde indicators.orderflow. */
  sample: (of) => set((s) => {
    if (!of) return s
    let changed = false
    const buffers = { ...s.buffers }
    for (const key of TRACKED_KEYS) {
      const v = of[key]
      if (v == null || !Number.isFinite(v)) continue
      const prev = buffers[key] || []
      // Un sample por tick (el sampler ya se dispara solo cuando cambian los
      // indicadores). Se pushea aunque el valor no cambie: así un valor estable
      // dibuja una línea plana en vez de quedar en placeholder para siempre.
      buffers[key] = prev.length >= MAX_SAMPLES ? [...prev.slice(1), v] : [...prev, v]
      changed = true
    }
    return changed ? { buffers } : s
  }),
}))

export default useSparklineStore

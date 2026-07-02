/**
 * sparklineStore.ts — historia rodante (ring buffers) para sparklines en vivo.
 *
 * El backend NO manda series temporales (solo el valor actual por TF). Para
 * dibujar un sparkline acumulamos client-side: en cada update de indicadores el
 * sampler (useSparklineSampler) empuja el valor de cada serie. Consecuencia:
 * arranca vacío al cargar y muestra la TENDENCIA RECIENTE en vivo (no histórico).
 *
 * Cada serie tiene un getter sobre un snapshot { of, oi } (orderflow + objeto oi),
 * así se pueden trackear valores DERIVADOS (ej. net = buy - sell) y de otras
 * fuentes (ej. oi.value) además de claves crudas de orderflow.
 */

import { create } from 'zustand'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']
const MAX_SAMPLES = 48

export interface Snapshot {
  of: Record<string, number>
  // NOTE: OI payload shape is external/dynamic — `any` here is intentional, see CLAUDE.md pragmatic typing note.
  oi: any
}

interface SparkSeries {
  id: string
  get: (snapshot: Snapshot) => number | null | undefined
}

function netOf(a: unknown, b: unknown): number | null {
  const av = Number(a)
  const bv = Number(b)
  if (!Number.isFinite(av) || !Number.isFinite(bv)) return null
  return av - bv
}

// Series a trackear (id del buffer + getter sobre el snapshot { of, oi }):
//   cvd_{tf}        → curva acumulada del CVD (tendencia lenta)
//   delta_{tf}      → delta por-barra (dinámico)
//   imb_net_{tf}    → net imbalance (buy_count - sell_count)
//   absorp_net_{tf} → net absorción (buy - sell)
//   oi_value        → open interest crudo (métrica global, no por-TF)
export const SPARK_SERIES: SparkSeries[] = [
  ...TIMEFRAMES.flatMap((tf) => [
    { id: `cvd_${tf}`, get: ({ of }: Snapshot) => of[`cvd_${tf}`] },
    { id: `delta_${tf}`, get: ({ of }: Snapshot) => of[`delta_${tf}`] },
    { id: `imb_net_${tf}`, get: ({ of }: Snapshot) => netOf(of[`imbalance_buy_count_${tf}`], of[`imbalance_sell_count_${tf}`]) },
    { id: `absorp_net_${tf}`, get: ({ of }: Snapshot) => netOf(of[`absorption_buy_${tf}`], of[`absorption_sell_${tf}`]) },
  ]),
  { id: 'oi_value', get: ({ oi }: Snapshot) => oi?.value },
]

interface SparklineState {
  buffers: Record<string, number[]>
  sample: (snapshot: Snapshot | null | undefined) => void
}

const useSparklineStore = create<SparklineState>()((set) => ({
  buffers: {}, // id -> number[]

  /** Empuja el valor actual de cada serie desde un snapshot { of, oi }. */
  sample: (snapshot) => set((s) => {
    if (!snapshot || !snapshot.of) return s
    let changed = false
    const buffers = { ...s.buffers }
    for (const serie of SPARK_SERIES) {
      const v = serie.get(snapshot)
      if (v == null || !Number.isFinite(v)) continue
      const prev = buffers[serie.id] || []
      // Un sample por tick (el sampler ya se dispara solo al cambiar indicadores).
      // Se pushea aunque el valor no cambie: un valor estable dibuja línea plana
      // en vez de quedar en placeholder para siempre.
      buffers[serie.id] = prev.length >= MAX_SAMPLES ? [...prev.slice(1), v] : [...prev, v]
      changed = true
    }
    return changed ? { buffers } : s
  }),
}))

export default useSparklineStore

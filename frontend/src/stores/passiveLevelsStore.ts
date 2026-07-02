import { create } from 'zustand'

export type PassiveLevel = unknown

export interface PassiveLevelsUpdatePayload {
  ts?: number
  current_price?: number
  preset?: string
  bucket_size?: number
  window_pct?: number
  bids?: PassiveLevel[]
  asks?: PassiveLevel[]
}

interface PassiveLevelsState {
  bids: PassiveLevel[]
  asks: PassiveLevel[]
  currentPrice: number
  preset: string
  lastUpdateTs: number
  stale: boolean

  applyPassiveLevelsUpdate: (payload: PassiveLevelsUpdatePayload | null | undefined) => void
  setPreset: (preset: string) => void
  markStale: (isStale: boolean) => void
}

/**
 * Store Zustand para Passive Levels (muros pasivos detectados por z-score MAD).
 * Shape del store: { bids, asks, currentPrice, preset, lastUpdateTs, stale }
 * Acceder SIEMPRE con selectores específicos — no suscribirse al store completo.
 */
const usePassiveLevelsStore = create<PassiveLevelsState>()((set, get) => ({
  bids: [],
  asks: [],
  currentPrice: 0,
  preset: 'MEDIUM',
  lastUpdateTs: 0,
  stale: false,

  /**
   * Aplica un payload passive_levels_update proveniente del WS o REST.
   * payload.data shape:
   *   { ts, current_price, preset, bucket_size, window_pct, bids: [...], asks: [...] }
   *
   * Guard: el preset del store (elegido por el usuario vía setPreset) es la fuente
   * de verdad. Si payload.preset está presente y no coincide con el store, el payload
   * pertenece a otro preset (broadcast global desfasado) y se descarta sin tocar estado.
   * Si payload.preset está ausente, se aplican los datos y se conserva el preset actual.
   */
  applyPassiveLevelsUpdate: (payload) => {
    if (!payload) return
    const currentPreset = get().preset
    if (payload.preset !== undefined && payload.preset !== currentPreset) {
      // Data for a different preset — ignore to prevent selector jumping
      return
    }
    set({
      bids: payload.bids ?? [],
      asks: payload.asks ?? [],
      currentPrice: payload.current_price ?? 0,
      lastUpdateTs: payload.ts ?? Date.now(),
      stale: false,
    })
  },

  /**
   * Establece el preset elegido por el usuario. Es la ÚNICA vía para cambiar preset.
   * La UI debe llamar también a fetchSnapshot(newPreset) después de esto para obtener
   * los datos del nuevo preset vía REST.
   */
  setPreset: (preset) => set({ preset }),

  markStale: (isStale) => set({ stale: isStale }),
}))

export default usePassiveLevelsStore

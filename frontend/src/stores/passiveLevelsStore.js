import { create } from 'zustand'

/**
 * Store Zustand para Passive Levels (muros pasivos detectados por z-score MAD).
 * Shape del store: { bids, asks, currentPrice, preset, lastUpdateTs, stale }
 * Acceder SIEMPRE con selectores específicos — no suscribirse al store completo.
 */
const usePassiveLevelsStore = create((set) => ({
  bids: [],
  asks: [],
  currentPrice: 0,
  preset: 'MEDIUM',
  lastUpdateTs: 0,
  stale: false,

  /**
   * Aplica un payload passive_levels_update proveniente del WS.
   * payload.data shape:
   *   { ts, current_price, preset, bucket_size, window_pct, bids: [...], asks: [...] }
   */
  applyPassiveLevelsUpdate: (payload) => {
    if (!payload) return
    set({
      bids: payload.bids ?? [],
      asks: payload.asks ?? [],
      currentPrice: payload.current_price ?? 0,
      preset: payload.preset ?? 'MEDIUM',
      lastUpdateTs: payload.ts ?? Date.now(),
      stale: false,
    })
  },

  setPreset: (preset) => set({ preset }),

  markStale: (isStale) => set({ stale: isStale }),
}))

export default usePassiveLevelsStore

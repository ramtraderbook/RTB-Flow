/**
 * uiStore.js — estado transversal de UI (no de mercado).
 *
 * Por ahora solo controla la pausa del tape: cuando tapePaused es true, los
 * componentes de tape (ÓRDENES AGRESIVAS) congelan su render sobre el último
 * snapshot en vez de seguir el stream. Es UI-only: el store de mercado sigue
 * acumulando datos por debajo; solo se congela la presentación.
 */

import { create } from 'zustand'

const useUiStore = create((set) => ({
  tapePaused: false,
  toggleTapePaused: () => set((s) => ({ tapePaused: !s.tapePaused })),
  setTapePaused: (val) => set({ tapePaused: !!val }),
}))

export default useUiStore

/**
 * Store Zustand para el historial discreto de señales.
 * Mantiene un buffer FIFO en memoria; la UI aplica filtros por nivel.
 */

import { create } from 'zustand'

const MAX_SIGNALS = 500
const LEVELS = ['CRITICAL', 'IMPORTANT', 'INFO'] as const

type SignalLevel = (typeof LEVELS)[number]

export interface Signal {
  level: SignalLevel
  [key: string]: unknown
}

type SignalFilters = Record<SignalLevel, boolean>

interface SignalCounts extends Record<SignalLevel, number> {
  total: number
}

interface SignalsState {
  signals: Signal[]
  filters: SignalFilters

  push: (signal: Signal) => void
  clear: () => void
  toggleLevel: (level: string) => void
  getFiltered: () => Signal[]
  getCounts: () => SignalCounts
}

const useSignalsStore = create<SignalsState>()((set, get) => ({
  signals: [],
  filters: { CRITICAL: true, IMPORTANT: true, INFO: true },

  push(signal) {
    set((state) => {
      const next = [...state.signals, signal]
      return { signals: next.length > MAX_SIGNALS ? next.slice(next.length - MAX_SIGNALS) : next }
    })
  },

  clear() {
    set({ signals: [] })
  },

  toggleLevel(level) {
    if (!LEVELS.includes(level as SignalLevel)) return
    set((state) => ({
      filters: {
        ...state.filters,
        [level]: !state.filters[level as SignalLevel],
      },
    }))
  },

  // Selectores de conveniencia para la futura Fase 2.
  getFiltered() {
    const { signals, filters } = get()
    return signals.filter((signal) => filters[signal.level])
  },

  getCounts() {
    return get().signals.reduce(
      (acc, signal) => {
        acc[signal.level] = (acc[signal.level] ?? 0) + 1
        acc.total += 1
        return acc
      },
      { CRITICAL: 0, IMPORTANT: 0, INFO: 0, total: 0 } as SignalCounts
    )
  },
}))

export default useSignalsStore

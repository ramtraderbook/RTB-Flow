/**
 * alertsStore.ts — estado de las alertas del dashboard (toasts + config).
 *
 * - config: master mute + por-detector { toast, sound }. Persistido en
 *   localStorage para que las preferencias sobrevivan recargas.
 * - toasts: cola FIFO en memoria de toasts activos; la UI los renderiza y
 *   cada uno se auto-descarta por tiempo.
 *
 * El detector (hooks/useAlertDetector.js) es el productor de toasts; los
 * componentes de components/alerts/ son los consumidores.
 */

import { create } from 'zustand'
import { ALERT_ORDER } from '../components/alerts/alertDefs'

const STORAGE_KEY = 'rtb.alerts.config.v1'
const MAX_TOASTS = 6

interface DetectorChannels {
  toast: boolean
  sound: boolean
}

type Detectors = Record<string, DetectorChannels>

export interface Toast {
  id: number
  ts: number
  [key: string]: unknown
}

interface AlertsConfig {
  masterMuted: boolean
  detectors: Detectors
}

interface AlertsState extends AlertsConfig {
  toasts: Toast[]
  /** True mientras el popover de config de AlertsMenu está abierto. */
  menuOpen: boolean

  pushToast: (toast: Omit<Toast, 'id' | 'ts'>) => number
  dismissToast: (id: number) => void
  clearToasts: () => void
  setMenuOpen: (open: boolean) => void
  toggleMaster: () => void
  toggleChannel: (detectorId: string, channel: keyof DetectorChannels) => void
  isChannelActive: (detectorId: string, channel: keyof DetectorChannels) => boolean
}

function defaultDetectors(): Detectors {
  const d: Detectors = {}
  for (const id of ALERT_ORDER as string[]) d[id] = { toast: true, sound: true }
  return d
}

function loadConfig(): AlertsConfig {
  const base: AlertsConfig = { masterMuted: false, detectors: defaultDetectors() }
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return base
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return base
    return {
      masterMuted: !!parsed.masterMuted,
      // Merge defensivo: detectores nuevos heredan default aunque falten en localStorage.
      detectors: { ...base.detectors, ...(parsed.detectors || {}) },
    }
  } catch {
    return base
  }
}

function persist(state: AlertsConfig): void {
  try {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({ masterMuted: state.masterMuted, detectors: state.detectors })
    )
  } catch {
    /* ignore */
  }
}

let _toastSeq = 0

const useAlertsStore = create<AlertsState>()((set, get) => ({
  ...loadConfig(),
  toasts: [],
  menuOpen: false,

  /** Agrega un toast a la cola; retorna su id para dismiss programático. */
  pushToast(toast) {
    const id = ++_toastSeq
    set((s) => ({ toasts: [...s.toasts, { ...toast, id, ts: Date.now() }].slice(-MAX_TOASTS) }))
    return id
  },

  dismissToast(id) {
    set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) }))
  },

  clearToasts() {
    set({ toasts: [] })
  },

  setMenuOpen(open) {
    set({ menuOpen: open })
  },

  toggleMaster() {
    set((s) => {
      const next = { ...s, masterMuted: !s.masterMuted }
      persist(next)
      return { masterMuted: next.masterMuted }
    })
  },

  /** Cambia un canal ('toast' | 'sound') de un detector. */
  toggleChannel(detectorId, channel) {
    set((s) => {
      const prev = s.detectors[detectorId] || { toast: true, sound: true }
      const detectors = { ...s.detectors, [detectorId]: { ...prev, [channel]: !prev[channel] } }
      persist({ ...s, detectors })
      return { detectors }
    })
  },

  /**
   * Resuelve si un detector debe emitir por un canal, respetando el master mute.
   * Sound siempre queda silenciado si masterMuted; toast se sigue mostrando.
   */
  isChannelActive(detectorId, channel) {
    const s = get()
    const det = s.detectors[detectorId]
    if (!det || !det[channel]) return false
    if (channel === 'sound' && s.masterMuted) return false
    return true
  },
}))

export default useAlertsStore

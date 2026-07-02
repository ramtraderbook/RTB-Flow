/**
 * alertsStore.js — estado de las alertas del dashboard (toasts + config).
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

function defaultDetectors() {
  const d = {}
  for (const id of ALERT_ORDER) d[id] = { toast: true, sound: true }
  return d
}

function loadConfig() {
  const base = { masterMuted: false, detectors: defaultDetectors() }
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

function persist(state) {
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

const useAlertsStore = create((set, get) => ({
  ...loadConfig(),
  toasts: [],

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

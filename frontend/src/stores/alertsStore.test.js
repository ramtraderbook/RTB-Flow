import { describe, it, expect, beforeEach } from 'vitest'
import useAlertsStore from './alertsStore'

// Estado base entre tests: limpiar toasts y restaurar config por defecto.
function resetStore() {
  const s = useAlertsStore.getState()
  s.clearToasts()
  if (s.masterMuted) s.toggleMaster()
  for (const id of Object.keys(s.detectors)) {
    if (!s.detectors[id].toast) s.toggleChannel(id, 'toast')
    if (!s.detectors[id].sound) s.toggleChannel(id, 'sound')
  }
}

describe('alertsStore', () => {
  beforeEach(() => resetStore())

  it('pushToast agrega un toast con id y lo devuelve', () => {
    const id = useAlertsStore.getState().pushToast({ detectorId: 'whale', title: 'Whale', message: 'x' })
    const toasts = useAlertsStore.getState().toasts
    expect(toasts).toHaveLength(1)
    expect(toasts[0].id).toBe(id)
    expect(toasts[0].detectorId).toBe('whale')
  })

  it('dismissToast elimina solo el toast indicado', () => {
    const a = useAlertsStore.getState().pushToast({ detectorId: 'whale', title: 'A' })
    useAlertsStore.getState().pushToast({ detectorId: 'signal', title: 'B' })
    useAlertsStore.getState().dismissToast(a)
    const toasts = useAlertsStore.getState().toasts
    expect(toasts).toHaveLength(1)
    expect(toasts[0].title).toBe('B')
  })

  it('la cola de toasts está acotada (máx 6)', () => {
    for (let i = 0; i < 10; i++) useAlertsStore.getState().pushToast({ detectorId: 'whale', title: `t${i}` })
    expect(useAlertsStore.getState().toasts).toHaveLength(6)
    // Se conservan los más recientes.
    expect(useAlertsStore.getState().toasts[5].title).toBe('t9')
  })

  it('isChannelActive respeta el toggle por canal', () => {
    const s = useAlertsStore.getState()
    expect(s.isChannelActive('whale', 'toast')).toBe(true)
    s.toggleChannel('whale', 'toast')
    expect(useAlertsStore.getState().isChannelActive('whale', 'toast')).toBe(false)
  })

  it('master mute silencia el sonido pero no el toast', () => {
    const s = useAlertsStore.getState()
    s.toggleMaster()
    const s2 = useAlertsStore.getState()
    expect(s2.masterMuted).toBe(true)
    expect(s2.isChannelActive('whale', 'sound')).toBe(false)
    expect(s2.isChannelActive('whale', 'toast')).toBe(true)
  })
})

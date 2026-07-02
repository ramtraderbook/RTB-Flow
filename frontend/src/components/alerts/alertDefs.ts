/**
 * alertDefs.js — definición de los detectores de alerta del dashboard live.
 *
 * Cada detector describe cómo se presenta (label, icono, color semántico) y su
 * tono de sonido. Los colores respetan docs/FRONTEND_STYLE_GUIDE.md:
 *   whale     → amarillo (whale/warning)
 *   cascade   → rojo (alarma)
 *   spoofing  → amarillo depth-spoofing (#eab308)
 *   signal    → verde/rojo según dirección (color base neutro-verde)
 *
 * El orden de ALERT_ORDER define el orden en el panel de config.
 */

export interface AlertSound {
  freq: number
  duration: number
  type: string
}

export interface AlertDef {
  id: string
  label: string
  icon: string
  color: string
  sound: AlertSound
}

export const ALERT_DEFS: Record<string, AlertDef> = {
  signal: {
    id: 'signal',
    label: 'Señal LONG / SHORT',
    icon: '📈',
    color: '#22c55e',
    sound: { freq: 520, duration: 0.16, type: 'triangle' },
  },
  whale: {
    id: 'whale',
    label: 'Whale ≥ 1 BTC',
    icon: '🐋',
    color: '#f59e0b',
    sound: { freq: 880, duration: 0.12, type: 'sine' },
  },
  cascade: {
    id: 'cascade',
    label: 'Cascade Liquidation',
    icon: '⚡',
    color: '#ef4444',
    sound: { freq: 300, duration: 0.22, type: 'sawtooth' },
  },
  spoofing: {
    id: 'spoofing',
    label: 'Spoofing (Depth)',
    icon: '🎭',
    color: '#eab308',
    sound: { freq: 660, duration: 0.14, type: 'square' },
  },
}

export const ALERT_ORDER: string[] = ['signal', 'whale', 'cascade', 'spoofing']

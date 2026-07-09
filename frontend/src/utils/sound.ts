/**
 * sound.js — beeps de alerta sintetizados con Web Audio API.
 *
 * No usa archivos de audio: genera tonos cortos on-the-fly. Si el navegador no
 * expone AudioContext (o el entorno de test), degrada a no-op silencioso.
 *
 * El AudioContext se crea lazy y se reutiliza. Muchos navegadores lo arrancan
 * "suspended" hasta la primera interacción del usuario; playBeep intenta
 * resumirlo, pero nunca lanza si falla (política de autoplay).
 */

let _ctx: AudioContext | null = null

function getCtx(): AudioContext | null {
  if (typeof window === 'undefined') return null
  const AC = window.AudioContext || (window as any).webkitAudioContext
  if (!AC) return null
  if (!_ctx) {
    try {
      _ctx = new AC()
    } catch {
      return null
    }
  }
  return _ctx
}

/**
 * Reproduce un beep corto.
 * @param opts.freq     — frecuencia en Hz (default 440)
 * @param opts.duration — duración en segundos (default 0.12)
 * @param opts.type     — forma de onda (default 'sine')
 * @param opts.gain     — volumen 0..1 (default 0.05)
 */
export interface BeepOptions {
  freq?: number
  duration?: number
  type?: OscillatorType
  gain?: number
}

export function playBeep({ freq = 440, duration = 0.12, type = 'sine', gain = 0.05 }: BeepOptions = {}): void {
  const ctx = getCtx()
  if (!ctx) return
  try {
    if (ctx.state === 'suspended') ctx.resume()
    const osc = ctx.createOscillator()
    const amp = ctx.createGain()
    osc.type = type
    osc.frequency.value = freq
    osc.connect(amp)
    amp.connect(ctx.destination)

    const t0 = ctx.currentTime
    amp.gain.setValueAtTime(gain, t0)
    // Decaimiento exponencial para que el beep no "clickee" al cortar.
    amp.gain.exponentialRampToValueAtTime(0.0001, t0 + duration)
    osc.start(t0)
    osc.stop(t0 + duration)
  } catch {
    // Audio no disponible en este contexto — ignorar.
  }
}

let audioCtx: AudioContext | null = null

function getAudioContext(): AudioContext | null {
  const Ctor = window.AudioContext || (window as any).webkitAudioContext
  if (!Ctor) return null
  if (!audioCtx) audioCtx = new Ctor()
  return audioCtx
}

export function primeGeneratorDoneSound(): void {
  try {
    const ctx = getAudioContext()
    if (ctx?.state === 'suspended') ctx.resume().catch(() => undefined)
  } catch {
    return
  }
}

export function playGeneratorDoneSound(): void {
  try {
    const ctx = getAudioContext()
    if (!ctx) return
    if (ctx.state === 'suspended') ctx.resume().catch(() => undefined)

    const now = ctx.currentTime
    const notes = [880, 1174.66, 1567.98]

    notes.forEach((frequency, index) => {
      const start = now + index * 0.12
      const stop = start + 0.1
      const oscillator = ctx.createOscillator()
      const gain = ctx.createGain()

      oscillator.type = 'sine'
      oscillator.frequency.setValueAtTime(frequency, start)
      gain.gain.setValueAtTime(0.0001, start)
      gain.gain.exponentialRampToValueAtTime(0.16, start + 0.015)
      gain.gain.exponentialRampToValueAtTime(0.0001, stop)

      oscillator.connect(gain)
      gain.connect(ctx.destination)
      oscillator.start(start)
      oscillator.stop(stop)
    })
  } catch {
    return
  }
}

import { useEffect, useState } from 'react'
import { formatNumber } from '../../utils/format'

type Fidelity = { status: string; message_es?: string; started_at?: string }

export default function FidelityRefreshPanel({ fidelity, onReady, onStatusChange }: { fidelity: Fidelity; onReady: () => void; onStatusChange?: (status: string) => void }) {
  const [status, setStatus] = useState(fidelity.status)
  const [started, setStarted] = useState(() => Date.now())
  const [elapsed, setElapsed] = useState(0)

  useEffect(() => { setStatus(fidelity.status) }, [fidelity.status])
  useEffect(() => { onStatusChange?.(status) }, [status, onStatusChange])
  useEffect(() => {
    if (status !== 'refreshing') return
    let cancelled = false
    const timer = window.setInterval(async () => {
      setElapsed(Math.floor((Date.now() - started) / 1000))
      try {
        const response = await fetch('/api/generator/fidelity-gates')
        if (!response.ok) throw new Error('status')
        const state = await response.json()
        if (cancelled) return
        if (state.status === 'ready') { setStatus('ready'); onReady() }
        else if (!['running', 'needed'].includes(state.status)) setStatus('failed')
      } catch { if (!cancelled) setStatus('failed') }
    }, 1000)
    return () => { cancelled = true; window.clearInterval(timer) }
  }, [status, started, onReady])

  const start = async () => {
    setStarted(Date.now()); setElapsed(0); setStatus('refreshing')
    try {
      const response = await fetch('/api/generator/fidelity-gates', { method: 'POST' })
      if (!response.ok) throw new Error('start')
      const state = await response.json()
      if (state.status === 'ready') { setStatus('ready'); onReady() }
      else if (!['running', 'needed'].includes(state.status)) setStatus('failed')
    } catch { setStatus('failed') }
  }
  if (status === 'ready') return null
  return <div>
    <strong>Verificación de fidelidad pendiente</strong>
    <p>La evidencia vigente es necesaria para lanzar; la verificación no saltea el control.</p>
    {status === 'refreshing' ? <p role="status">Verificación de fidelidad en curso · {formatNumber(elapsed, 0)} s transcurridos</p> : <>
      {status === 'failed' && <p role="alert">La verificación de fidelidad falló o fue interrumpida. Revisá el registro del servidor.</p>}
      <button type="button" onClick={start}>Ejecutar verificación (~15 min)</button>
    </>}
  </div>
}

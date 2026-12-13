import { useEffect, useState } from 'react'
import { formatNumber } from '../../utils/format'

type TranscriptRecord = {
  phase: string
  attempt: number
  model: string
  tokens_in: number
  tokens_out: number
  cost: number
  messages: { role: string; content: string }[]
  response: string | null
  error_class?: string | null
}

export default function LLMTranscriptViewer({ runId, iteration, onClose }: { runId: string; iteration: number; onClose: () => void }) {
  const [records, setRecords] = useState<TranscriptRecord[] | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    setRecords(null)
    setError('')
    fetch(`/api/generator/llm/runs/${encodeURIComponent(runId)}/transcript?iteration=${iteration}`, { signal: controller.signal })
      .then(async response => {
        if (response.status === 404) throw new Error('Sin transcripción (corrida anterior a esta función)')
        if (!response.ok) throw new Error(`No se pudo cargar la transcripción (HTTP ${response.status})`)
        return response.json()
      })
      .then(data => setRecords(data))
      .catch(err => { if (!controller.signal.aborted) setError(err.message || 'No se pudo cargar la transcripción') })
    return () => controller.abort()
  }, [runId, iteration])

  return (
    <div role="dialog" aria-label={`Conversación de la iteración ${iteration}`} style={{ position: 'fixed', inset: 0, zIndex: 100, background: 'var(--color-panel-alt)', overflowY: 'auto', padding: '24px 16px' }}>
      <div className="bg-panel" style={{ maxWidth: 1000, margin: 'auto', padding: 16, border: '1px solid var(--color-border)', borderRadius: 10, color: 'var(--color-text)', fontSize: 12 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between' }}><strong>Conversación — iteración {iteration}</strong><button onClick={onClose}>Cerrar</button></div>
        {error && <p>{error}</p>}
        {!error && records === null && <p>Cargando conversación…</p>}
        {records?.length === 0 && <p>Sin llamadas para esta iteración.</p>}
        {records?.map((record, index) => (
          <section key={index} style={{ borderTop: '1px solid var(--color-border-row)', padding: '12px 0' }}>
            <div>Fase: {record.phase} · Intento: {record.attempt} · Modelo: {record.model}</div>
            <div>Tokens entrada: {formatNumber(record.tokens_in ?? 0, 0)} · salida: {formatNumber(record.tokens_out ?? 0, 0)} · Costo: ${formatNumber(record.cost ?? 0, 3)}</div>
            {record.messages?.map((message, i) => <div key={i}><strong>{message.role === 'user' ? 'Usuario' : message.role === 'assistant' ? 'Asistente' : message.role}</strong><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontFamily: 'monospace' }}>{message.content}</pre></div>)}
            <strong>Respuesta</strong><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontFamily: 'monospace' }}>{record.response ?? (record.error_class ? `Error: ${record.error_class}` : '—')}</pre>
          </section>
        ))}
      </div>
    </div>
  )
}

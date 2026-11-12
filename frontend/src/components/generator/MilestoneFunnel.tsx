import { useCallback, useEffect, useState } from 'react'
import { useGeneratorStore } from '../../hooks/useGenerator'
import LLMFunnel from './LLMFunnel'

/** Read-only iteration funnel for the milestone currently shown in ResultsTable. */
export default function MilestoneFunnel() {
  const runId = useGeneratorStore((s) => s.runId)
  const status = useGeneratorStore((s) => s.status)
  const [result, setResult] = useState<{ runId: string; funnel: any; error: string | null } | null>(null)
  const fetchFunnel = useCallback(async () => {
    if (!runId) return
    const current = () => useGeneratorStore.getState().runId === runId && useGeneratorStore.getState().runType === 'milestone'
    try {
      const response = await fetch(`/api/generator/llm/runs/${runId}/funnel`)
      if (!current()) return
      if (response.ok) {
        const funnel = await response.json()
        if (current()) setResult({ runId, funnel, error: null })
      } else if (current()) {
        setResult({ runId, funnel: null, error: response.status === 404 ? null : `No se pudo cargar el embudo (HTTP ${response.status}).` })
      }
    } catch {
      if (current()) setResult({ runId, funnel: null, error: 'No se pudo cargar el embudo (sin conexión con el backend).' })
    }
  }, [runId])

  useEffect(() => {
    void Promise.resolve().then(fetchFunnel)
    if (status !== 'generating' && status !== 'backtesting') return
    const timer = setInterval(fetchFunnel, 4000)
    return () => clearInterval(timer)
  }, [fetchFunnel, status])

  const current = result?.runId === runId ? result : null
  return <>
    {current?.error && <div role="alert">{current.error} <button type="button" onClick={fetchFunnel}>Reintentar</button></div>}
    <LLMFunnel funnel={current?.funnel} />
  </>
}

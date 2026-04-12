import { useState, useEffect, useCallback } from 'react'

const API_BASE = 'http://localhost:8000'

export default function useAnalysis() {
  const [analysis, setAnalysis] = useState(null)
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState(null)
  const [lastGeneratedAt, setLastGeneratedAt] = useState(null)
  // latestGeneratedAt: solo se actualiza cuando generateAnalysis tiene éxito
  // (no al cargar desde historial) — usado para el badge "viendo historial"
  const [latestGeneratedAt, setLatestGeneratedAt] = useState(null)
  const [userContext, setUserContext] = useState('')
  const [history, setHistory] = useState([])
  const [historyLoading, setHistoryLoading] = useState(false)

  // Al montar: cargar último análisis e historial
  useEffect(() => {
    fetchLastAnalysis()
    fetchHistory()
  }, [])

  const fetchLastAnalysis = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/analysis/last`)
      if (res.ok) {
        const data = await res.json()
        setAnalysis(data)
        setLastGeneratedAt(data.generated_at || null)
      }
      // 404 = no hay análisis previo, es normal al inicio
    } catch {
      // Error de red — ignorar silenciosamente al montar
    }
  }, [])

  const fetchHistory = useCallback(async () => {
    setHistoryLoading(true)
    try {
      const res = await fetch(`${API_BASE}/api/analysis/history`)
      if (res.ok) {
        const data = await res.json()
        setHistory(data)
      }
    } catch {
      // Silencioso
    } finally {
      setHistoryLoading(false)
    }
  }, [])

  const loadHistoryItem = useCallback(async (index) => {
    try {
      const res = await fetch(`${API_BASE}/api/analysis/history/${index}`)
      if (res.ok) {
        const data = await res.json()
        setAnalysis(data)
        setLastGeneratedAt(data.generated_at || null)
        setError(null)
      } else {
        setError('Error cargando análisis del historial')
      }
    } catch {
      setError('Error cargando análisis del historial')
    }
  }, [])

  const generateAnalysis = useCallback(async () => {
    setIsLoading(true)
    setError(null)

    try {
      const res = await fetch(`${API_BASE}/api/analysis/generate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_context: userContext }),
      })

      if (res.status === 409) {
        setError('Análisis en progreso, espere que termine...')
        return
      }

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}))
        setError(errData.detail || `Error del servidor (${res.status})`)
        return
      }

      const data = await res.json()
      setAnalysis(data)
      setLastGeneratedAt(data.generated_at || null)
      // latestGeneratedAt solo se actualiza al generar (no al cargar historial)
      setLatestGeneratedAt(data.generated_at || null)
      // Refrescar historial tras generar
      fetchHistory()
      return true   // señal de éxito para el caller
    } catch (err) {
      setError('Error de conexión con el backend')
    } finally {
      setIsLoading(false)
    }
    return false
  }, [userContext, fetchHistory])

  const clearAnalysis = useCallback(() => {
    setAnalysis(null)
    setError(null)
  }, [])

  return {
    analysis,
    isLoading,
    error,
    lastGeneratedAt,
    latestGeneratedAt,
    userContext,
    history,
    historyLoading,
    generateAnalysis,
    setUserContext,
    clearAnalysis,
    loadHistoryItem,
    refreshHistory: fetchHistory,
  }
}

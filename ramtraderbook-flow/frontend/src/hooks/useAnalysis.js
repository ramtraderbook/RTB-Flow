import { useState, useEffect, useCallback } from 'react'

const API_BASE = 'http://localhost:8000'

export default function useAnalysis() {
  const [analysis, setAnalysis] = useState(null)
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState(null)
  const [lastGeneratedAt, setLastGeneratedAt] = useState(null)
  const [userContext, setUserContext] = useState('')

  // Al montar: intentar cargar el último análisis si existe
  useEffect(() => {
    fetchLastAnalysis()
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
    } catch (err) {
      if (err.name === 'AbortError') {
        setError('Tiempo de espera agotado. Intenta de nuevo.')
      } else {
        setError('Error de conexión con el backend')
      }
    } finally {
      setIsLoading(false)
    }
  }, [userContext])

  const clearAnalysis = useCallback(() => {
    setAnalysis(null)
    setError(null)
  }, [])

  return {
    analysis,
    isLoading,
    error,
    lastGeneratedAt,
    userContext,
    generateAnalysis,
    setUserContext,
    clearAnalysis,
  }
}

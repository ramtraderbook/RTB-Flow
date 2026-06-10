import { useState, useEffect, useCallback, useRef } from 'react'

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
  const [useMemory, setUseMemory] = useState(true)
  const [history, setHistory] = useState([])
  const [historyLoading, setHistoryLoading] = useState(false)

  // Catálogo de modelos (cargado desde backend)
  const [models, setModels] = useState([])
  const [defaultModelId, setDefaultModelId] = useState(null)
  const [selectedModel, setSelectedModel] = useState(null)
  const [selectedTemperature, setSelectedTemperature] = useState(null)
  const [modelsError, setModelsError] = useState(null)

  const pollRef = useRef(null)

  // ── Fetch helpers ────────────────────────────────────────────────────────

  const fetchModels = useCallback(async () => {
    setModelsError(null)
    try {
      const res = await fetch(`${API_BASE}/api/analysis/models`)
      if (res.ok) {
        const data = await res.json()
        setModels(data.models || [])
        setDefaultModelId(data.default || null)
        setSelectedModel((prev) => prev || data.default || null)
        const defaultMeta = (data.models || []).find((m) => m.id === data.default)
        if (defaultMeta) {
          setSelectedTemperature((prev) => prev ?? defaultMeta.temp_recommended)
        }
      } else {
        setModelsError('No se pudo cargar el catálogo de modelos')
      }
    } catch {
      setModelsError('No se pudo conectar con el backend para cargar modelos')
    }
  }, [])

  const handleSelectModel = useCallback((modelId) => {
    setSelectedModel(modelId)
    const meta = models.find((m) => m.id === modelId)
    if (meta) setSelectedTemperature(meta.temp_recommended)
  }, [models])

  const fetchLastAnalysis = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/analysis/last`)
      if (res.ok) {
        const data = await res.json()
        setAnalysis(data)
        setLastGeneratedAt(data.generated_at || null)
      }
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

  // ── Polling ──────────────────────────────────────────────────────────────

  const stopPolling = useCallback(() => {
    if (pollRef.current) {
      clearInterval(pollRef.current)
      pollRef.current = null
    }
  }, [])

  const startPolling = useCallback(() => {
    if (pollRef.current) return  // ya está corriendo
    pollRef.current = setInterval(async () => {
      try {
        const res = await fetch(`${API_BASE}/api/analysis/status`)
        if (!res.ok) return
        const data = await res.json()
        if (!data.in_progress) {
          clearInterval(pollRef.current)
          pollRef.current = null
          setIsLoading(false)
          setError(null)
          // Cargar el análisis recién terminado y refrescar historial
          const r = await fetch(`${API_BASE}/api/analysis/last`)
          if (r.ok) {
            const d = await r.json()
            setAnalysis(d)
            setLastGeneratedAt(d.generated_at || null)
            setLatestGeneratedAt(d.generated_at || null)
          }
          // Refrescar historial
          fetch(`${API_BASE}/api/analysis/history`)
            .then((r2) => r2.ok ? r2.json() : null)
            .then((d2) => { if (d2) setHistory(d2) })
            .catch(() => {})
        }
      } catch {
        // silencioso — el backend puede tardar
      }
    }, 5000)
  }, [])

  // ── Al montar: cargar datos + sincronizar estado con backend ────────────

  useEffect(() => {
    fetchLastAnalysis()
    fetchHistory()
    fetchModels()
    // Sincronizar: si el backend tiene un análisis en progreso, arrancar poll
    fetch(`${API_BASE}/api/analysis/status`)
      .then((r) => r.ok ? r.json() : null)
      .then((data) => {
        if (data?.in_progress) {
          setIsLoading(true)
          setError('Análisis en progreso, espere que termine...')
          startPolling()
        }
      })
      .catch(() => {})
    return () => stopPolling()  // cleanup al desmontar
  }, [fetchLastAnalysis, fetchHistory, fetchModels, startPolling, stopPolling])

  // ── Acciones ─────────────────────────────────────────────────────────────

  const generateAnalysis = useCallback(async () => {
    setIsLoading(true)
    setError(null)

    const body = { user_context: userContext, use_memory: useMemory }
    if (selectedModel) body.model = selectedModel
    if (selectedTemperature !== null && selectedTemperature !== undefined) {
      body.temperature = selectedTemperature
    }

    const controller = new AbortController()
    const timeoutId = setTimeout(() => {
      controller.abort()
    }, 360_000) // 6 min — suficiente para Sonnet/GPT largos

    try {
      const res = await fetch(`${API_BASE}/api/analysis/generate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal: controller.signal,
      })
      clearTimeout(timeoutId)

      if (res.status === 409) {
        // Backend ocupado — iniciar poll para detectar cuando termina
        setError('Análisis en progreso, espere que termine...')
        startPolling()
        return false
      }

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}))
        const detail = errData.detail || `Error del servidor (${res.status})`
        // Map status codes to user-friendly messages
        if (res.status === 429) {
          setError(detail) // throttle or rate limit — already descriptive from backend
        } else if (res.status === 503) {
          setError(`Configuración faltante: ${detail}`)
        } else if (res.status === 504) {
          setError(`Timeout: ${detail}`)
        } else if (res.status === 502) {
          setError(`Sin conexión al proveedor: ${detail}`)
        } else {
          setError(detail)
        }
        setIsLoading(false)
        return false
      }

      const data = await res.json()
      setAnalysis(data)
      setLastGeneratedAt(data.generated_at || null)
      setLatestGeneratedAt(data.generated_at || null)
      fetchHistory()
      setIsLoading(false)
      return true

    } catch (err) {
      clearTimeout(timeoutId)
      if (err?.name === 'AbortError') {
        // Timeout de 6 min — el backend sigue corriendo, iniciar poll
        setError('Análisis en progreso, espere que termine...')
        startPolling()
      } else {
        setError('Error de conexión con el backend')
        setIsLoading(false)
      }
      return false
    }
  }, [userContext, useMemory, selectedModel, selectedTemperature, fetchHistory, startPolling])

  const clearAnalysis = useCallback(() => {
    setAnalysis(null)
    setError(null)
  }, [])

  const cancelAnalysis = useCallback(async () => {
    stopPolling()
    try {
      // Reset invalidates the generation token on the backend.
      // If the provider call is still running, its result will be discarded.
      await fetch(`${API_BASE}/api/analysis/reset`, { method: 'POST' })
    } catch {
      // silencioso
    }
    setIsLoading(false)
    setError(null)
  }, [stopPolling])

  return {
    analysis,
    isLoading,
    error,
    lastGeneratedAt,
    latestGeneratedAt,
    userContext,
    useMemory,
    history,
    historyLoading,
    models,
    defaultModelId,
    selectedModel,
    selectedTemperature,
    modelsError,
    generateAnalysis,
    setUserContext,
    setUseMemory,
    handleSelectModel,
    setSelectedTemperature,
    clearAnalysis,
    cancelAnalysis,
    loadHistoryItem,
    refreshHistory: fetchHistory,
  }
}

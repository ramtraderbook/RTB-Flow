import { useState, useEffect, useCallback, useRef, type Dispatch, type SetStateAction } from 'react'
import { API_BASE as DATA_API_BASE } from '../config/endpoints'

// Only the Lab profile uses the same-origin proxy; existing profiles remain direct.
const API_BASE = import.meta.env.VITE_APP_PROFILE === 'lab' ? '' : DATA_API_BASE

// AI Analysis REST payloads are intentionally loosely typed — shape is
// defined by the backend LLM pipeline and can evolve without a hard contract.
export type AnalysisResult = Record<string, any>

export interface ModelOption {
  id: string
  label: string
  input_cost?: number
  output_cost?: number
  context_window?: number
  temp_recommended?: number
  temp_note?: string
  // false = modelo de razonamiento que descarta `temperature` (el backend la
  // omite del request). La UI oculta el slider en ese caso.
  supports_temperature?: boolean
  [key: string]: any
}

export interface UseAnalysisReturn {
  analysis: AnalysisResult | null
  isLoading: boolean
  error: string | null
  lastGeneratedAt: string | null
  latestGeneratedAt: string | null
  userContext: string
  useMemory: boolean
  history: AnalysisResult[]
  historyLoading: boolean
  models: ModelOption[]
  defaultModelId: string | null
  selectedModel: string | null
  selectedTemperature: number | null
  modelsError: string | null
  generateAnalysis: () => Promise<boolean>
  setUserContext: (value: string) => void
  setUseMemory: Dispatch<SetStateAction<boolean>>
  handleSelectModel: (modelId: string) => void
  setSelectedTemperature: (value: number) => void
  clearAnalysis: () => void
  cancelAnalysis: () => Promise<void>
  loadHistoryItem: (index: number) => Promise<void>
  refreshHistory: () => Promise<void>
}

export default function useAnalysis(): UseAnalysisReturn {
  const [analysis, setAnalysis] = useState<AnalysisResult | null>(null)
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [lastGeneratedAt, setLastGeneratedAt] = useState<string | null>(null)
  // latestGeneratedAt: solo se actualiza cuando generateAnalysis tiene éxito
  // (no al cargar desde historial) — usado para el badge "viendo historial"
  const [latestGeneratedAt, setLatestGeneratedAt] = useState<string | null>(null)
  const [userContext, setUserContext] = useState('')
  const [useMemory, setUseMemory] = useState(true)
  const [history, setHistory] = useState<AnalysisResult[]>([])
  const [historyLoading, setHistoryLoading] = useState(false)

  // Catálogo de modelos (cargado desde backend)
  const [models, setModels] = useState<ModelOption[]>([])
  const [defaultModelId, setDefaultModelId] = useState<string | null>(null)
  const [selectedModel, setSelectedModel] = useState<string | null>(null)
  const [selectedTemperature, setSelectedTemperature] = useState<number | null>(null)
  const [modelsError, setModelsError] = useState<string | null>(null)

  const pollTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pollingActiveRef = useRef(false)
  const pollInFlightRef = useRef(false)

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
        const defaultMeta = (data.models || []).find((m: ModelOption) => m.id === data.default)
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

  const handleSelectModel = useCallback((modelId: string) => {
    setSelectedModel(modelId)
    const meta = models.find((m) => m.id === modelId)
    if (meta) setSelectedTemperature(meta.temp_recommended ?? null)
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

  const loadHistoryItem = useCallback(async (index: number) => {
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

  // Polling no reentrante: setTimeout recursivo + guard in-flight, en vez de
  // setInterval con callback async. Si el backend tarda más que el intervalo
  // (5s), setInterval encolaría requests concurrentes; acá el próximo tick
  // solo se agenda cuando el anterior terminó, y pollingActiveRef corta el
  // loop en cualquier punto (incluso a mitad de un fetch en vuelo).
  const stopPolling = useCallback(() => {
    pollingActiveRef.current = false
    if (pollTimeoutRef.current) {
      clearTimeout(pollTimeoutRef.current)
      pollTimeoutRef.current = null
    }
  }, [])

  const startPolling = useCallback(() => {
    if (pollingActiveRef.current) return  // ya está corriendo
    pollingActiveRef.current = true

    const tick = async () => {
      if (!pollingActiveRef.current) return
      if (pollInFlightRef.current) {
        // Nunca debería pasar (recursión espera al fetch anterior), pero es
        // un guard defensivo contra reentrancia.
        pollTimeoutRef.current = setTimeout(tick, 5000)
        return
      }
      pollInFlightRef.current = true
      try {
        const res = await fetch(`${API_BASE}/api/analysis/status`)
        if (!pollingActiveRef.current) return
        if (!res.ok) return
        const data = await res.json()
        if (!pollingActiveRef.current) return
        if (!data.in_progress) {
          pollingActiveRef.current = false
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
          return
        }
      } catch {
        // silencioso — el backend puede tardar
      } finally {
        pollInFlightRef.current = false
      }
      if (pollingActiveRef.current) {
        pollTimeoutRef.current = setTimeout(tick, 5000)
      }
    }

    tick()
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

  const generateAnalysis = useCallback(async (): Promise<boolean> => {
    setIsLoading(true)
    setError(null)

    const body: Record<string, any> = { user_context: userContext, use_memory: useMemory }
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

    } catch (err: any) {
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

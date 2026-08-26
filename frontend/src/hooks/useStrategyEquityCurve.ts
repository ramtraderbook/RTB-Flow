import { useEffect, useState } from 'react'

const API = '/api/generator'
const curveCache = new Map<string, [number, number][]>()

type EquityPoint = [number, number]

function normalizePoint(point: any): EquityPoint | null {
  if (Array.isArray(point)) {
    const ts = Number(point[0])
    const equity = Number(point[1])
    return Number.isFinite(ts) && Number.isFinite(equity) ? [ts, equity] : null
  }

  if (point && typeof point === 'object') {
    const ts = Number(point.timestamp ?? point.time ?? point.ts ?? point.t)
    const equity = Number(point.equity ?? point.value ?? point.capital ?? point.y)
    return Number.isFinite(ts) && Number.isFinite(equity) ? [ts, equity] : null
  }

  return null
}

function normalizeCurve(raw: any): EquityPoint[] {
  if (!Array.isArray(raw)) return []
  return raw.map(normalizePoint).filter((p): p is EquityPoint => p !== null)
}

export interface UseStrategyEquityCurveResult {
  curve: EquityPoint[]
  loading: boolean
  error: string | null
}

export default function useStrategyEquityCurve(strategyId: string | number | null | undefined): UseStrategyEquityCurveResult {
  const [curve, setCurve] = useState<EquityPoint[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!strategyId) {
      queueMicrotask(() => {
        setCurve([])
        setError(null)
      })
      return
    }

    const cacheKey = String(strategyId)
    if (curveCache.has(cacheKey)) {
      queueMicrotask(() => {
        setCurve(curveCache.get(cacheKey)!)
        setError(null)
      })
      return
    }

    const controller = new AbortController()
    queueMicrotask(() => {
      setLoading(true)
      setError(null)
    })

    fetch(`${API}/strategies/${strategyId}`, { signal: controller.signal })
      .then(async (res) => {
        if (!res.ok) {
          if (res.status === 404) throw new Error('Estrategia no encontrada.')
          if (res.status === 503) throw new Error('Backend no disponible.')
          throw new Error(`Error HTTP ${res.status}.`)
        }
        return res.json()
      })
      .then((data) => {
        const normalized = normalizeCurve(data?.equity_curve_json || data?.equity_curve || [])
        curveCache.set(cacheKey, normalized)
        setCurve(normalized)
      })
      .catch((err) => {
        if (err.name === 'AbortError') return
        setError(err.message || 'Error cargando equity curve.')
        setCurve([])
      })
      .finally(() => setLoading(false))

    return () => controller.abort()
  }, [strategyId])

  return { curve, loading, error }
}

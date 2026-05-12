import { useEffect, useState } from 'react'

const API = '/api/generator'
const curveCache = new Map()

function normalizePoint(point) {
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

function normalizeCurve(raw) {
  if (!Array.isArray(raw)) return []
  return raw.map(normalizePoint).filter(Boolean)
}

export default function useStrategyEquityCurve(strategyId) {
  const [curve, setCurve] = useState([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)

  useEffect(() => {
    if (!strategyId) {
      setCurve([])
      setError(null)
      return
    }

    if (curveCache.has(strategyId)) {
      setCurve(curveCache.get(strategyId))
      setError(null)
      return
    }

    const controller = new AbortController()
    setLoading(true)
    setError(null)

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
        curveCache.set(strategyId, normalized)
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

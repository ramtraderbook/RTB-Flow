/**
 * useStrategyTrades — Hook para cargar trades y stats de una estrategia.
 *
 * API pública:
 *   const { trades, total, stats, loading, error, hasMore,
 *           filters, setFilters, sort, setSort, loadMore, reload }
 *         = useStrategyTrades(strategyId, { pageSize: 100 })
 *
 * Comportamiento:
 * - Al montar: fetch página 0 + stats en paralelo.
 * - Cambio de filters/sort: reset trades=[], offset=0, refetch.
 * - stats es GLOBAL de la estrategia (no filtrado); no cambia con filtros.
 * - AbortController cancela requests previos al cambiar parámetros.
 * - loadMore incrementa por pageSize (máx 100).
 */

import { useState, useEffect, useCallback, useRef } from 'react'

const API = '/api/generator'
const DEFAULT_PAGE = 100

export interface TradeFilters {
  pnl_filter: string
  exit_reason: string
  direction: string
  market_mode: string
  is_partial: string | boolean
  [key: string]: any
}

export interface TradeSort {
  field: string
  order: 'asc' | 'desc'
}

function buildQuery(params: Record<string, any>): string {
  const q = new URLSearchParams()
  Object.entries(params).forEach(([k, v]) => {
    if (v !== null && v !== undefined && v !== '') q.set(k, v)
  })
  return q.toString() ? `?${q}` : ''
}

function errorMessage(status: number): string {
  if (status === 404) return 'Estrategia no encontrada.'
  if (status === 422) return 'Parámetros inválidos en la consulta.'
  if (status === 503) return 'Backend no disponible. Reintentá en un momento.'
  return `Error HTTP ${status}.`
}

export interface UseStrategyTradesOptions {
  pageSize?: number
}

export interface UseStrategyTradesResult {
  trades: any[]
  total: number
  stats: any
  loading: boolean
  error: string | null
  hasMore: boolean
  filters: TradeFilters
  setFilters: (partial: Partial<TradeFilters>) => void
  sort: TradeSort
  setSort: (next: string | Partial<TradeSort>) => void
  loadMore: () => Promise<void>
  reload: () => void
}

export default function useStrategyTrades(
  strategyId: string | number | null | undefined,
  { pageSize = DEFAULT_PAGE }: UseStrategyTradesOptions = {}
): UseStrategyTradesResult {
  const effectivePageSize = Math.min(pageSize, DEFAULT_PAGE)
  const [trades, setTrades] = useState<any[]>([])
  const [total, setTotal] = useState(0)
  const [stats, setStats] = useState<any>(null)
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [offset, setOffset] = useState(0)

  const [filters, setFiltersRaw] = useState<TradeFilters>({
    pnl_filter: '',
    exit_reason: '',
    direction: '',
    market_mode: '',
    is_partial: '',
  })

  const [sort, setSortRaw] = useState<TradeSort>({
    field: 'trade_idx',
    order: 'asc',
  })

  // Ref para AbortController de lista
  const abortRef = useRef<AbortController | null>(null)

  const setFilters = useCallback((partial: Partial<TradeFilters>) => {
    setFiltersRaw((prev) => ({ ...prev, ...partial }))
  }, [])

  const setSort = useCallback((next: string | Partial<TradeSort>) => {
    setSortRaw((prev) => {
      if (typeof next === 'string') {
        return {
          field: next,
          order: prev.field === next ? (prev.order === 'asc' ? 'desc' : 'asc') : 'asc',
        }
      }
      const field = next?.field || prev.field
      const order = next?.order || (prev.field === field ? (prev.order === 'asc' ? 'desc' : 'asc') : 'asc')
      return { field, order }
    })
  }, [])

  // Fetch stats (global, no filtrado)
  // Abortable: recibe el mismo signal que fetchTrades para que una respuesta
  // stale (de un strategyId/efecto anterior) nunca pise el estado vigente.
  const fetchStats = useCallback(async (signal?: AbortSignal) => {
    if (!strategyId) return
    try {
      const res = await fetch(`${API}/strategies/${strategyId}/trades/stats`, { signal })
      if (signal?.aborted) return
      if (!res.ok) return
      const data = await res.json()
      if (signal?.aborted) return
      setStats(data)
    } catch (err: any) {
      if (err?.name === 'AbortError') return
      // stats son secundarios, no bloquear
    }
  }, [strategyId])

  // Fetch página de trades
  const fetchTrades = useCallback(
    async (currentOffset: number, reset: boolean, signal?: AbortSignal) => {
      if (!strategyId) return
      const params = {
        offset: currentOffset,
        limit: effectivePageSize,
        sort: sort.field,
        order: sort.order,
        ...(filters.pnl_filter && { pnl_filter: filters.pnl_filter }),
        ...(filters.exit_reason && { exit_reason: filters.exit_reason }),
        ...(filters.direction && { direction: filters.direction }),
        ...(filters.market_mode && { market_mode: filters.market_mode }),
        ...(filters.is_partial !== '' && { is_partial: filters.is_partial }),
      }
      const url = `${API}/strategies/${strategyId}/trades${buildQuery(params)}`

      try {
        const res = await fetch(url, { signal })
        if (!res.ok) throw new Error(errorMessage(res.status))
        const data = await res.json()
        if (reset) {
          setTrades(data.trades || [])
        } else {
          setTrades((prev) => [...prev, ...(data.trades || [])])
        }
        setTotal(data.total ?? 0)
        setError(null)
      } catch (err: any) {
        if (err.name === 'AbortError') return
        setError(err.message)
      }
    },
    [strategyId, sort, filters, effectivePageSize]
  )

  // Efecto principal: cuando cambian strategyId, sort o filters → reset completo
  useEffect(() => {
    if (!strategyId) return
    // Cancelar request previo
    if (abortRef.current) abortRef.current.abort()
    const controller = new AbortController()
    abortRef.current = controller

    setOffset(0)
    setTrades([])
    setTotal(0)
    setError(null)
    setLoading(true)

    Promise.all([
      fetchTrades(0, true, controller.signal),
      fetchStats(controller.signal),
    ]).finally(() => {
      // Si este efecto ya fue cancelado (cleanup abortó el controller antes de
      // que la promesa resolviera), no pisar el `loading` del efecto vigente.
      if (!controller.signal.aborted) setLoading(false)
    })

    return () => {
      controller.abort()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [strategyId, sort.field, sort.order, filters.pnl_filter, filters.exit_reason, filters.direction, filters.market_mode, filters.is_partial])

  const hasMore = trades.length < total

  const loadMore = useCallback(async () => {
    if (!hasMore || loadingMore || loading) return
    const nextOffset = offset + effectivePageSize
    setOffset(nextOffset)
    setLoadingMore(true)
    const controller = new AbortController()
    await fetchTrades(nextOffset, false, controller.signal)
    setLoadingMore(false)
  }, [hasMore, loadingMore, loading, offset, effectivePageSize, fetchTrades])

  const reload = useCallback(() => {
    if (!strategyId) return
    if (abortRef.current) abortRef.current.abort()
    const controller = new AbortController()
    abortRef.current = controller
    setOffset(0)
    setTrades([])
    setTotal(0)
    setError(null)
    setLoading(true)
    Promise.all([
      fetchTrades(0, true, controller.signal),
      fetchStats(controller.signal),
    ]).finally(() => {
      if (!controller.signal.aborted) setLoading(false)
    })
  }, [strategyId, fetchTrades, fetchStats])

  return {
    trades,
    total,
    stats,
    loading: loading || loadingMore,
    error,
    hasMore,
    filters,
    setFilters,
    sort,
    setSort,
    loadMore,
    reload,
  }
}

import { useEffect, useState } from 'react'
import { fetchJson, HOURLY_FLOW_URLS } from './modelApi'
import {
  mapHistoryPayload,
  mapResultsPayload,
  mapScorePayload,
  mapTradesPayload,
} from './modelFormat'

export const MODEL_POLL_MS = 60_000

const ENDPOINTS = [
  { key: 'score', url: HOURLY_FLOW_URLS.score, map: mapScorePayload },
  { key: 'history', url: HOURLY_FLOW_URLS.history, map: mapHistoryPayload },
  { key: 'trades', url: HOURLY_FLOW_URLS.trades, map: mapTradesPayload },
  { key: 'results', url: HOURLY_FLOW_URLS.results, map: mapResultsPayload },
]

function emptyState() {
  return {
    score: { data: null, error: null, stale: false, loaded: false },
    history: { data: null, error: null, stale: false, loaded: false },
    trades: { data: null, error: null, stale: false, loaded: false },
    results: { data: null, error: null, stale: false, loaded: false },
  }
}

function applyResult(prevEntry, settled, mapFn) {
  if (settled.status === 'fulfilled') {
    const body = settled.value
    if (body && typeof body === 'object') {
      try {
        const data = mapFn(body)
        return { ...prevEntry, data, error: null, stale: false, loaded: true }
      } catch (err) {
        return {
          ...prevEntry,
          error: err && err.message ? err.message : 'Respuesta inválida del servicio',
          stale: true,
          loaded: true,
        }
      }
    }
    return {
      ...prevEntry,
      error: 'Respuesta inválida del servicio',
      stale: true,
      loaded: true,
    }
  }
  const reason = settled.reason
  const message = reason && reason.message ? reason.message : 'Error de red'
  return { ...prevEntry, error: message, stale: true, loaded: true }
}

/**
 * Polls the four read-only model endpoints every 60 s only while the page is
 * visible. Each endpoint keeps its last good payload and marks itself stale on
 * error; one failed endpoint never blanks the others. All four results commit in
 * a single state update per poll.
 */
export default function useModelData() {
  const [state, setState] = useState(emptyState)

  useEffect(() => {
    let cancelled = false
    let inFlight = false
    let timer = null

    const run = async () => {
      if (cancelled || inFlight) return
      if (typeof document !== 'undefined' && document.visibilityState !== 'visible') return
      inFlight = true
      const settled = await Promise.allSettled(ENDPOINTS.map((ep) => fetchJson(ep.url)))
      inFlight = false
      if (cancelled) return
      setState((prev) => {
        const next = { ...prev }
        ENDPOINTS.forEach((ep, index) => {
          next[ep.key] = applyResult(prev[ep.key], settled[index], ep.map)
        })
        return next
      })
    }

    const startTimer = () => {
      if (timer) clearInterval(timer)
      timer = setInterval(() => {
        if (typeof document !== 'undefined' && document.visibilityState !== 'visible') return
        run()
      }, MODEL_POLL_MS)
    }

    const stopTimer = () => {
      if (timer) {
        clearInterval(timer)
        timer = null
      }
    }

    const onVisibility = () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
        run()
        startTimer()
      } else {
        stopTimer()
      }
    }

    if (typeof document === 'undefined' || document.visibilityState === 'visible') {
      run()
      startTimer()
    }
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVisibility)
    }
    return () => {
      cancelled = true
      stopTimer()
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', onVisibility)
      }
    }
  }, [])

  return state
}

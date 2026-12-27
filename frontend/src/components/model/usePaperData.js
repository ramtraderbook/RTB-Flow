import { useEffect, useState } from 'react'
import { fetchJson, PAPER_URLS } from './modelApi'
import { loadDemo } from './paperDemo'

export const PAPER_POLL_MS = 30_000

const EMPTY = { data: null, error: null, stale: false, loaded: false }

/**
 * Read-only polling of the paper endpoints every 30 s while the page is visible.
 * Each endpoint settles on its own and keeps its last good payload on error.
 * Outside the Paper tab only the state is read (for the mode switch).
 */
export default function usePaperData(withDetail, demo = null) {
  const [state, setState] = useState(() => Object.fromEntries(Object.keys(PAPER_URLS).map((k) => [k, EMPTY])))

  useEffect(() => {
    let cancelled = false
    if (demo) {
      loadDemo(demo).then((fixture) => { if (!cancelled) setState(fixture) })
      return () => { cancelled = true }
    }
    const busy = new Set()
    const keys = withDetail ? Object.keys(PAPER_URLS) : ['status']
    const read = async (key) => {
      if (busy.has(key)) return
      busy.add(key)
      let patch
      try {
        const body = await fetchJson(PAPER_URLS[key])
        if (!body || typeof body !== 'object') throw new Error('Respuesta inválida del servicio')
        patch = { data: body, error: null, stale: false, loaded: true }
      } catch (err) {
        patch = { error: err?.message || 'Error de red', stale: true, loaded: true }
      }
      busy.delete(key)
      if (!cancelled) setState((prev) => ({ ...prev, [key]: { ...prev[key], ...patch } }))
    }
    const run = () => {
      if (document.visibilityState === 'visible') keys.forEach(read)
    }
    run()
    const timer = setInterval(run, PAPER_POLL_MS)
    document.addEventListener('visibilitychange', run)
    return () => {
      cancelled = true
      clearInterval(timer)
      document.removeEventListener('visibilitychange', run)
    }
  }, [withDetail, demo])

  return state
}

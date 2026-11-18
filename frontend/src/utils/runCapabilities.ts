/** Vistas disponibles de un run (GET /llm/runs/{id}/capabilities); null si no se pudo saber. */
export type RunCapabilities = { milestone: boolean; quality_dashboard: boolean }

// El historial y el panel de calidad abren el mismo run casi a la vez: una sola consulta
// en vuelo/reciente por run. Los fallos no se recuerdan, para reintentar la próxima vez.
const TTL_MS = 5000
const cache = new Map<string, { at: number; value: Promise<RunCapabilities | null> }>()

async function load(runId: string): Promise<RunCapabilities | null> {
  try {
    const res = await fetch(`/api/generator/llm/runs/${encodeURIComponent(runId)}/capabilities`)
    if (!res.ok) return null
    const data = await res.json()
    if (typeof data?.milestone !== 'boolean' || typeof data?.quality_dashboard !== 'boolean') return null
    return { milestone: data.milestone, quality_dashboard: data.quality_dashboard }
  } catch {
    return null
  }
}

export function fetchCapabilities(runId: string): Promise<RunCapabilities | null> {
  const hit = cache.get(runId)
  if (hit && Date.now() - hit.at < TTL_MS) return hit.value
  const value = load(runId).then(result => {
    if (result === null) cache.delete(runId)
    return result
  })
  cache.set(runId, { at: Date.now(), value })
  return value
}

export function clearCapabilitiesCache(): void {
  cache.clear()
}

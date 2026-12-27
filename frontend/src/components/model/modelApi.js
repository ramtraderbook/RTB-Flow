export const HOURLY_FLOW_BASE = (import.meta.env.VITE_HOURLY_FLOW_URL || 'http://127.0.0.1:8003').replace(/\/+$/, '')

export const HOURLY_FLOW_URLS = {
  hours: `${HOURLY_FLOW_BASE}/api/hourly-flow?hours=72`,
  health: `${HOURLY_FLOW_BASE}/api/hourly-flow/health`,
  score: `${HOURLY_FLOW_BASE}/api/hourly-flow/model-score`,
  history: `${HOURLY_FLOW_BASE}/api/hourly-flow/model-history?hours=168`,
  trades: `${HOURLY_FLOW_BASE}/api/hourly-flow/model-trades`,
  results: `${HOURLY_FLOW_BASE}/api/hourly-flow/model-results`,
}

export async function fetchJson(url) {
  const response = await fetch(url)
  let body = null
  try {
    body = await response.json()
  } catch {
    body = null
  }
  if (!response.ok) {
    const raw = body && typeof body === 'object' ? (body.detail ?? body.error ?? body.message) : null
    const detail = typeof raw === 'string' ? raw : raw ? JSON.stringify(raw) : `HTTP ${response.status}`
    const err = new Error(detail)
    err.status = response.status
    throw err
  }
  return body
}

const paper = (path) => `${HOURLY_FLOW_BASE}/api/hourly-flow/${path}`

export const PAPER_URLS = {
  status: paper('paper-status'),
  tradesA: paper('paper-trades?account=A'),
  tradesB: paper('paper-trades?account=B'),
  equityA: paper('paper-equity?account=A'),
  equityB: paper('paper-equity?account=B'),
}

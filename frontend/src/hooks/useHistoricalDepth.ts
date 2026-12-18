import { useEffect, useState } from 'react'
import { API_BASE } from '../config/endpoints'
import { columnFromApiRow, type Column, type DepthHistoryApiRow } from './useDepthHistory'

export const HISTORICAL_MIN = '2026-06-17T00:00'
export const HISTORICAL_MAX = '2026-12-13T23:59:59'
const PROVIDER = 'cryptohftdata'
const EMPTY: Column[] = []

type ArchiveSnapshot = { url: string; columns: Column[]; error: boolean }

export function historicalEndMs(value: string): number | null {
  // datetime-local supplies no offset. Interpret the entered time as UTC.
  const end = Date.parse(`${value}Z`)
  return end >= Date.parse(`${HISTORICAL_MIN}Z`) && end <= Date.parse(`${HISTORICAL_MAX}Z`) ? end : null
}

export default function useHistoricalDepth(window: string, bucket: number, end: number | null) {
  const url = end === null ? null : `${API_BASE}/api/dom/depth-history?${new URLSearchParams({
    provider: PROVIDER, end: String(end), window, bucket: String(bucket),
  })}`
  const [snapshot, setSnapshot] = useState<ArchiveSnapshot | null>(null)

  useEffect(() => {
    if (!url) return
    const controller = new AbortController()
    void (async () => {
      try {
        const response = await fetch(url, { signal: controller.signal })
        if (!response.ok) throw new Error('Archive request failed')
        const data = await response.json()
        if (data.provider !== PROVIDER || data.fidelity !== 'uncertified'
            || data.bucket_size !== bucket || !Array.isArray(data.columns)) {
          throw new Error('Unexpected archive response')
        }
        // Preserve the grid, even where no book is reconstructible. Gap rows
        // are blank with a marker, never liquidity inferred from another row.
        const columns = data.available === true ? (data.columns as DepthHistoryApiRow[])
          .filter((row) => row && Number.isFinite(row.ts))
          .map((row): Column => (!row.gap && columnFromApiRow(row)) || {
            ts: row.ts, price: NaN, buckets: new Map(), gap: row.gap === true,
          }) : EMPTY
        if (!controller.signal.aborted) setSnapshot({ url, columns, error: false })
      } catch {
        if (!controller.signal.aborted) setSnapshot({ url, columns: EMPTY, error: true })
      }
    })()
    return () => controller.abort()
  }, [url, bucket])

  // Do not display a completed response for an older UTC window or bucket.
  const current = snapshot?.url === url ? snapshot : null
  return { columns: current?.columns ?? EMPTY, pending: url !== null && current === null, error: current?.error === true }
}

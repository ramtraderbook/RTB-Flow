import { it, expect, vi, afterEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { useCandidateArtifacts } from '../useCampaignData'

afterEach(() => vi.unstubAllGlobals())
it('does not fetch performance unless explicitly enabled', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  const { result } = renderHook(() => useCandidateArtifacts('c', 'a'))
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
  expect(fetch.mock.calls.some(([url]) => String(url).endsWith('/performance'))).toBe(false)
  act(() => result.current.refresh())
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(6))
  expect(fetch.mock.calls.some(([url]) => String(url).endsWith('/performance'))).toBe(false)
})
it('keeps report and run available when performance fails', async () => {
  vi.stubGlobal('fetch', vi.fn(async url => String(url).endsWith('/performance') ? { ok: false, status: 503, json: async () => ({ detail: 'offline' }) } : { ok: true, json: async () => String(url).endsWith('/transitions') ? [] : { campaign_id: 'c', candidate_id: 'a' } }))
  const { result } = renderHook(() => useCandidateArtifacts('c', 'a', { performance: true }))
  await waitFor(() => expect(result.current.performance.error?.status).toBe(503))
  expect(result.current.report.data.candidate_id).toBe('a')
  expect(result.current.runReport.data.candidate_id).toBe('a')
})
it('ignores a superseded performance response', async () => {
  let finish
  vi.stubGlobal('fetch', vi.fn(url => String(url).includes('/a/performance') ? new Promise(resolve => { finish = resolve }) : Promise.resolve({ ok: true, json: async () => String(url).endsWith('/transitions') ? [] : { campaign_id: 'c', candidate_id: 'b' } })))
  const { result, rerender } = renderHook(({ id }) => useCandidateArtifacts('c', id, { performance: true }), { initialProps: { id: 'a' } })
  await waitFor(() => expect(finish).toBeDefined())
  rerender({ id: 'b' })
  await waitFor(() => expect(result.current.performance.data?.candidate_id).toBe('b'))
  await act(async () => finish({ ok: true, json: async () => ({ campaign_id: 'c', candidate_id: 'a' }) }))
  expect(result.current.performance.data.candidate_id).toBe('b')
})

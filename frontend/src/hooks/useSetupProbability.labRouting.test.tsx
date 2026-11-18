import { renderHook, waitFor, cleanup, act } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

afterEach(() => { cleanup(); vi.unstubAllEnvs(); vi.unstubAllGlobals(); localStorage.clear(); vi.resetModules() })

it.each([
  ['', 'http://lab:8001', 'http://data:8000'],
  ['data', 'http://lab:8001', 'http://data:8000'],
  ['lab', '', `${window.location.protocol}//${window.location.hostname}:8001`],
  ['lab', 'http://lab:8001', 'http://lab:8001'],
])('routes real research fetches for profile %s and Lab URL %s', async (profile, lab, expected) => {
  vi.stubEnv('VITE_APP_PROFILE', profile)
  vi.stubEnv('VITE_API_BASE_URL', 'http://data:8000')
  vi.stubEnv('VITE_LAB_URL', lab)
  const fetchMock = vi.fn().mockResolvedValue({ ok: false, status: 503, json: async () => ({ detail: 'unavailable' }) })
  vi.stubGlobal('fetch', fetchMock)
  const hooks = await import('./useSetupProbability')
  const view = renderHook(() => ({
    studies: hooks.useStudies(), live: hooks.useLiveScenarios(), books: hooks.useBooks('B'),
    detail: hooks.useBookDetail('B__book'), cell: hooks.useCellDetail('B', 'cell'),
    job: hooks.useBookBuildJob(),
  }))
  await act(async () => { await view.result.current.job.launch({ study_id: 'B', date_from: '2026-01-01', date_to: '2026-01-02' }) })
  await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(7))
  const urls = fetchMock.mock.calls.map(call => String(call[0]))
  for (const path of ['/studies', '/live/scenarios', '/books?study_id=B', '/books/B__book?page=1&page_size=50', '/cells/B/cell', '/jobs', '/books/build']) {
    expect(urls).toContain(`${expected}/api/research${path}`)
  }
  expect(urls.every(url => url.startsWith(`${expected}/api/research/`))).toBe(true)
})

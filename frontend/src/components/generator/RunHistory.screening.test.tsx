import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import RunHistory from './RunHistory'
import { useGeneratorStore } from '../../hooks/useGenerator'
import { clearCapabilitiesCache } from '../../utils/runCapabilities'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true); clearCapabilitiesCache() })

it('does not rename an unscoped pass fraction as Cribado candidates', () => {
  useGeneratorStore.setState({ runHistory: [{ run_id: 'llm_a', run_type: 'llm', iters_passed: 2, iters_total: 4, candidates_count: 2 }], loadHistory: vi.fn() })
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  expect(screen.queryByText(/candidatas de Cribado/)).not.toBeInTheDocument()
  expect(screen.getByRole('cell', { name: /Pasaron Cribado: no disponible/ })).toHaveTextContent('—')
  expect(screen.getByRole('cell', { name: /2 filas guardadas/ })).toHaveTextContent(/^2$/)
  expect(screen.queryByRole('cell', { name: /Pasaron Cribado: 2/ })).not.toBeInTheDocument()
  expect(screen.queryByText(/2 filas guardadas/)).not.toBeInTheDocument()
})

it.each([
  ['milestone', 200, { state: 'VALIDATED', shortlist: [{ strategy_id: 7, rank: 1 }] }],
  ['llm', 404, {}],
])('selects %s using persisted milestone metadata, not the id', async (expected, code, data) => {
  const fetchMock = vi.fn(async (url: string) => ({ ok: code === 200 || !url.includes('/milestones/'), status: url.includes('/milestones/') ? code : 200,
    json: async () => url.includes('/milestones/') ? data : [] }))
  vi.stubGlobal('fetch', fetchMock)
  useGeneratorStore.setState({ ...initial, status: 'idle', runHistory: [{ run_id: 'opaque-id', run_type: 'llm' }], loadHistory: vi.fn() }, true)
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  fireEvent.click(screen.getByText('opaque-id'))
  await waitFor(() => expect(useGeneratorStore.getState().runType).toBe(expected))
  expect(useGeneratorStore.getState().runId).toBe('opaque-id')
  if (expected === 'milestone') expect(useGeneratorStore.getState().results[0].id).toBe(7)
})

it('does not replace an active run when selecting history', () => {
  useGeneratorStore.setState({ ...initial, status: 'generating', runId: 'active', runType: 'llm', runHistory: [{ run_id: 'other', run_type: 'llm' }], loadHistory: vi.fn() }, true)
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  fireEvent.click(screen.getByText('other'))
  expect(useGeneratorStore.getState().runId).toBe('active')
})

it('fails closed if milestone metadata cannot be read', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 503, json: async () => ({}) })))
  useGeneratorStore.setState({ ...initial, status: 'idle', runHistory: [{ run_id: 'llm_looks_classic', run_type: 'llm' }], loadHistory: vi.fn() }, true)
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  fireEvent.click(screen.getByText('llm_looks_classic'))
  await waitFor(() => expect(useGeneratorStore.getState().error).toBeTruthy())
  expect(useGeneratorStore.getState().runType).not.toBe('llm')
})

const LIVE = { active: true, run_id: 'opaque', run_type: 'milestone' }
const selectMilestone = async (metadata: unknown, active: unknown = LIVE, showToast = vi.fn()) => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/llm/runs/active')) {
      if (active === 'fail') throw new Error('offline')
      return { ok: true, status: 200, json: async () => active }
    }
    return { ok: true, status: 200, json: async () => metadata }
  }))
  useGeneratorStore.setState({ showToast })
  useGeneratorStore.setState({ ...initial, status: 'completed', runId: 'previous', selectedRunId: 'previous', runType: 'auto',
    results: [{ id: 99 }], allResults: [{ id: 99 }], runHistory: [{ run_id: 'opaque', run_type: 'llm' }], loadHistory: vi.fn(), showToast }, true)
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  fireEvent.click(screen.getByText('opaque'))
}

it.each([
  ['VALIDATED', 'completed'],
  ['COMPLETED_NO_VALIDATED_CANDIDATE', 'completed'],
  ['FAILED', 'error'],
  ['GENERATING', 'generating'],
  ['SHORTLISTED', 'generating'],
  ['VALIDATING', 'generating'],
])('maps milestone state %s to %s without claiming completion early', async (state, expected) => {
  await selectMilestone({ state, shortlist: [] })
  await waitFor(() => expect(useGeneratorStore.getState().runId).toBe('opaque'))
  expect(useGeneratorStore.getState()).toMatchObject({ runType: 'milestone', status: expected })
})

it.each([
  [{ state: {}, shortlist: [] }],
  [{ state: [], shortlist: [] }],
  [{ state: 'UNKNOWN_STATE', shortlist: [] }],
  [{ state: 'VALIDATED', shortlist: null }],
])('rejects malformed milestone metadata %j and keeps the previous selection', async (metadata) => {
  await selectMilestone(metadata)
  await waitFor(() => expect(useGeneratorStore.getState().error).toMatch(/No se pudo verificar el tipo de run/))
  expect(useGeneratorStore.getState()).toMatchObject({ runId: 'previous', selectedRunId: 'previous', runType: 'auto',
    status: 'completed', results: [{ id: 99 }], allResults: [{ id: 99 }] })
})

it('still opens AUTO/MANUAL history results during an active run without replacing it (as before)', () => {
  const loadRun = vi.fn()
  useGeneratorStore.setState({ ...initial, status: 'generating', runId: 'active', runType: 'milestone', loadRun,
    runHistory: [{ run_id: 'old-auto', run_type: 'auto' }], loadHistory: vi.fn() }, true)
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  fireEvent.click(screen.getByText('old-auto'))
  expect(loadRun).toHaveBeenCalledWith('old-auto')
  expect(useGeneratorStore.getState()).toMatchObject({ runId: 'active', runType: 'milestone', status: 'generating' })
})

it('tells the user why an LLM history row cannot open during an active run', () => {
  const showToast = vi.fn()
  useGeneratorStore.setState({ ...initial, status: 'generating', runId: 'active', runType: 'llm', showToast,
    runHistory: [{ run_id: 'other', run_type: 'llm' }], loadHistory: vi.fn() }, true)
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  fireEvent.click(screen.getByText('other'))
  expect(showToast).toHaveBeenCalledWith(expect.stringMatching(/run activo/), 'info')
  expect(useGeneratorStore.getState().runId).toBe('active')
})


it.each([
  ['another live run', { active: true, run_id: 'someone-else', run_type: 'milestone' }],
  ['no live run', { active: false, run_id: null }],
  ['unverifiable liveness', 'fail'],
])('shows a non-terminal milestone with %s as stopped instead of locking the UI', async (_label, active) => {
  const showToast = vi.fn()
  await selectMilestone({ state: 'VALIDATING', shortlist: [] }, active, showToast)
  await waitFor(() => expect(useGeneratorStore.getState().runId).toBe('opaque'))
  expect(useGeneratorStore.getState()).toMatchObject({ runType: 'milestone', status: 'stopped' })
  expect(showToast).toHaveBeenCalledWith(expect.stringMatching(/VALIDATING/), 'info')
})

it.each([
  [false, 'llm'],
  [true, 'milestone'],
])('uses run capabilities so a classic run is never probed as a milestone (milestone=%s)', async (milestone, expected) => {
  const fetchMock = vi.fn(async (url: string) => {
    if (url.endsWith('/capabilities')) return { ok: true, status: 200, json: async () => ({ run_id: 'cap-id', milestone, quality_dashboard: false }) }
    if (url.includes('/milestones/')) return { ok: true, status: 200, json: async () => ({ state: 'VALIDATED', shortlist: [] }) }
    return { ok: true, status: 200, json: async () => [] }
  })
  vi.stubGlobal('fetch', fetchMock)
  useGeneratorStore.setState({ ...initial, status: 'idle', runHistory: [{ run_id: 'cap-id', run_type: 'llm' }], loadHistory: vi.fn() }, true)
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  fireEvent.click(screen.getByText('cap-id'))
  await waitFor(() => expect(useGeneratorStore.getState().runType).toBe(expected))
  const probed = fetchMock.mock.calls.some(([url]) => String(url).includes('/llm/milestones/'))
  expect(probed).toBe(milestone)
})

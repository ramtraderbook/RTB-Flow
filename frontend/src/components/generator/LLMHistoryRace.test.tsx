import { StrictMode } from 'react'
import { act, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import LLMResultsPanel from './LLMResultsPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
const ok = (data: unknown) =>
  ({ ok: true, status: 200, json: async () => data }) as Response
const funnel = (n: number) => ({
  candidates: n, stages: [], by_screening_rule: {}, by_rejection_layer: {},
})
const begin = () => useGeneratorStore.setState({
  ...initial, runId: 'a', runType: 'llm', status: 'completed',
  llmIterations: [], llmTopResults: [],
}, true)

afterEach(() => {
  vi.unstubAllGlobals()
  useGeneratorStore.setState(initial, true)
})

it('ignores an old JSON body after selecting another history run', async () => {
  begin()
  let finish!: (value: unknown) => void
  const pending = new Promise((resolve) => { finish = resolve })
  const fetcher = vi.fn(async (url: string) => url.endsWith('/a/funnel')
    ? ({ ok: true, status: 200, json: () => pending }) as Response
    : ok(url.endsWith('/funnel') ? funnel(7)
      : url.endsWith('/status') ? { status: 'completed' } : []))
  vi.stubGlobal('fetch', fetcher)
  render(<LLMResultsPanel />)
  await waitFor(() =>
    expect(fetcher.mock.calls.some(([u]) => u.endsWith('/a/funnel'))).toBe(true))
  act(() => { useGeneratorStore.setState({ runId: 'b' }) })
  expect(await screen.findByText('Candidatas: 7')).toBeInTheDocument()
  await act(async () => { finish(funnel(1)); await pending })
  expect(screen.getByText('Candidatas: 7')).toBeInTheDocument()
})

it('ignores a stale error after selecting a, b, then a again', async () => {
  begin()
  let finish!: (value: Response) => void
  const pending = new Promise<Response>((resolve) => { finish = resolve })
  let aCalls = 0
  const fetcher = vi.fn(async (url: string) => {
    if (url.endsWith('/a/funnel') && ++aCalls === 1) return pending
    return ok(url.endsWith('/funnel') ? funnel(7)
      : url.endsWith('/status') ? { status: 'completed' } : [])
  })
  vi.stubGlobal('fetch', fetcher)
  render(<LLMResultsPanel />)
  await waitFor(() => expect(aCalls).toBe(1))
  act(() => { useGeneratorStore.setState({ runId: 'b' }) })
  expect(await screen.findByText('Candidatas: 7')).toBeInTheDocument()
  act(() => { useGeneratorStore.setState({ runId: 'a' }) })
  await waitFor(() => expect(aCalls).toBe(2))
  expect(await screen.findByText('Candidatas: 7')).toBeInTheDocument()
  await act(async () => {
    finish({ ok: false, status: 503 } as Response)
    await pending
  })
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(screen.getByText('Candidatas: 7')).toBeInTheDocument()
})


it.each(['status', 'iterations?only_passed=false'])(
  'rejects obsolete %s errors through StrictMode and A-B-A',
  async (source) => {
    begin()
    let finish!: (value: Response) => void
    const pending = new Promise<Response>((resolve) => { finish = resolve })
    let aCalls = 0
    let bCalls = 0
    const fetcher = vi.fn(async (url: string) => {
      if (url.endsWith(`/b/${source}`)) bCalls++
      if (url.endsWith(`/a/${source}`) && ++aCalls === 1) return pending
      return ok(url.endsWith('/funnel') ? funnel(7)
        : url.endsWith('/status') ? { status: 'completed' } : [])
    })
    vi.stubGlobal('fetch', fetcher)
    render(<StrictMode><LLMResultsPanel /></StrictMode>)
    await waitFor(() => expect(aCalls).toBeGreaterThanOrEqual(2))
    expect(await screen.findByText('Candidatas: 7')).toBeInTheDocument()
    act(() => { useGeneratorStore.setState({ runId: 'b' }) })
    await waitFor(() => expect(bCalls).toBeGreaterThan(0))
    expect(await screen.findByText('Candidatas: 7')).toBeInTheDocument()
    act(() => { useGeneratorStore.setState({ runId: 'a' }) })
    await waitFor(() => expect(aCalls).toBeGreaterThanOrEqual(3))
    expect(await screen.findByText('Candidatas: 7')).toBeInTheDocument()
    await act(async () => {
      finish({ ok: false, status: 503 } as Response)
      await pending
    })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  },
)

it.each([
  ['empty_shortlist', 'sin candidatas en la lista corta'],
  ['shortlist_exhausted', 'lista corta agotada (ninguna pasó el Replay)'],
  ['missing_signal_ledger', 'sin registro de señales'],
])('shows the milestone terminal reason %s and last rejection', async (reason, label) => {
  begin()
  useGeneratorStore.setState({ runType: 'milestone' })
  vi.stubGlobal('fetch', vi.fn(async () => ok({
    state: 'COMPLETED_NO_VALIDATED_CANDIDATE', terminal_reason: reason, shortlist: [],
    attempts: [
      { status: 'REJECTED', receipt: { reason: 'old_reason' } },
      { status: 'REJECTED', receipt: { reason: 'bounded_preflight_rejected' } },
      { status: 'INTERRUPTED', receipt: { reason: 'interrupted' } },
    ],
  })))
  render(<LLMResultsPanel section="live" />)
  const terminal = await screen.findByTestId('milestone-end-reason')
  expect(terminal).toBeVisible()
  expect(terminal).toHaveTextContent(`Motivo de fin: ${label} · último rechazo: prevalidación acotada rechazada`)
  expect(screen.queryByText(/old_reason/i)).not.toBeInTheDocument()
})

it('explains a missing signal ledger from the rejection receipt', async () => {
  begin()
  useGeneratorStore.setState({ runType: 'milestone' })
  vi.stubGlobal('fetch', vi.fn(async () => ok({
    state: 'COMPLETED_NO_VALIDATED_CANDIDATE', terminal_reason: 'shortlist_exhausted', shortlist: [],
    attempts: [{ status: 'REJECTED', receipt: {
      accepted: false, reason: 'bounded_preflight_rejected', error: 'MissingSignalLedgerError',
    } }],
  })))
  render(<LLMResultsPanel />)
  const reason = await screen.findByTestId('milestone-end-reason')
  expect(reason).toHaveTextContent(/lista corta agotada/i)
  expect(reason).toHaveTextContent(/sin registro de señales/i)
})

it('cleanup prevents an unmounted milestone response mutating the remounted same run', async () => {
  begin()
  useGeneratorStore.setState({ runType: 'milestone' })
  let finish!: (value: Response) => void
  const pending = new Promise<Response>((resolve) => { finish = resolve })
  let calls = 0
  vi.stubGlobal('fetch', vi.fn(async () =>
    ++calls === 1 ? pending : ok({ state: 'FAILED', shortlist: [] })))
  const old = render(<LLMResultsPanel />)
  await waitFor(() => expect(calls).toBe(1))
  old.unmount()
  render(<LLMResultsPanel />)
  await waitFor(() => expect(useGeneratorStore.getState().status).toBe('error'))
  await act(async () => {
    finish(ok({ state: 'VALIDATED', shortlist: [] }))
    await pending
  })
  expect(useGeneratorStore.getState().status).toBe('error')
})

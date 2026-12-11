import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import CandidateDetailPanel from './CandidateDetailPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'
import { resetReplayValidations } from '../../utils/replayValidationStore'

const initial = useGeneratorStore.getState()
const detail = { id: 42, run_id: 'owning-run', strategy_name: 'Alpha', yaml_content: 'name: Alpha',
  fitness_json: { avg_trade_pnl: 2.5, payout_ratio: 1.8, max_consecutive_losses: 3 },
  exit_breakdown: { stop_loss: { count: 3 } } }
const response = (data: unknown, status = 200) => ({ ok: status < 400, status, json: async () => data }) as Response
beforeEach(() => {
  resetReplayValidations()
  useGeneratorStore.setState({ ...initial, toast: null }, true)
})
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('hides the research section when the endpoint is disabled', async () => {
  let resolveResearch!: (value: Response) => void
  const pending = new Promise<Response>(resolve => { resolveResearch = resolve })
  const fetcher = vi.fn((url: string) => url.endsWith('/research') ? pending : Promise.resolve(response(detail)))
  vi.stubGlobal('fetch', fetcher)
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} showDetails={false} />)
  await screen.findByRole('button', { name: 'Guardar estrategia' })
  resolveResearch(response({}, 404))
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith('/api/generator/strategies/42/research'))
  await pending
  await waitFor(() => expect(screen.queryByText('Registro de investigación')).not.toBeInTheDocument())
})

it('displays research evidence and clearly labels unverified binding', async () => {
  const research = { hypothesis_id: 'idea-1', research: { archetype: 'momentum', thesis_fingerprint: 'fingerprint-1' },
    yaml: { raw_sha256: 'raw-hash', canonical_sha256: 'canonical-hash' },
    screening: { result_class: 'SCREENING', eligibility: 'candidate' },
    fresh_replay: { result_class: 'VALIDATED', approval: 'APPROVED', yaml_binding: 'UNVERIFIED' },
    campaigns: { state: 'NOT_LAUNCHED_BY_GENERATOR' } }
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/research') ? response(research) : response(detail)))
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} showDetails={false} />)
  expect(await screen.findByText('Registro de investigación')).toBeInTheDocument()
  for (const value of ['idea-1', 'momentum', 'fingerprint-1', 'raw-hash', 'canonical-hash', 'SCREENING', 'candidate', 'VALIDATED', 'APPROVED']) expect(screen.getByText(new RegExp(value))).toBeInTheDocument()
  expect(screen.getByText(/UNVERIFIED.*no verificado/i)).toBeInTheDocument()
  expect(screen.getByText('No lanzado por el Generador')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: /manifest/i })).toHaveAttribute('href', '/api/generator/strategies/42/research/export-manifest')
})

it('hides manifest and invalidates approval on mismatched bytes', async () => {
  const record = { research: {}, yaml: {}, screening: {}, fresh_replay: { result_class: 'VALIDATED', approval: 'INVALIDATED_BY_MISMATCH', yaml_binding: 'MISMATCH' } }
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/research') ? response(record) : response(detail)))
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} showDetails={false} />)
  expect(await screen.findByText('Bytes distintos a los validados — aprobación inválida')).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: /manifest/i })).not.toBeInTheDocument()
})

it.each([response({}, 500), response({ research: 'invalid', yaml: [], screening: {}, fresh_replay: {} })])('hides unavailable or malformed research', async (researchResponse) => {
  const fetcher = vi.fn(async (url: string) => url.endsWith('/research') ? researchResponse : response(detail))
  vi.stubGlobal('fetch', fetcher)
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} showDetails={false} />)
  await screen.findByRole('button', { name: 'Guardar estrategia' })
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith('/api/generator/strategies/42/research'))
  expect(screen.queryByText('Registro de investigación')).not.toBeInTheDocument()
})

it('keeps the full-window action beside missing historical evidence', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => response(detail)))
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} badge="Validada" candidate={{ result_class: 'VALIDATED' }} />)
  expect(await screen.findByText('Evidencia histórica no disponible')).toBeInTheDocument()
  expect(screen.getByText('No es una aprobación de Replay de ventana completa.')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Validar con Replay completo' })).toBeEnabled()
})

it('shows Sin desglose instead of zero KPIs when Ver operaciones has no historical rows', async () => {
  const emptyStats = {
    total_trades: 0, win_rate: 0, wins: 0, losses: 0, breakevens: 0,
    total_pnl_net: 0, avg_pnl_net: 0, best_trade_pnl: 0, worst_trade_pnl: 0,
    avg_duration_seconds: 0, exit_reasons: {}, by_market_mode: {},
  }
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const path = String(url)
    if (path.includes('/trades/stats')) return response(emptyStats)
    if (path.includes('/trades')) return response({ trades: [], total: 0 })
    return response({ ...detail, fitness_json: { ...detail.fitness_json, total_trades: 55 } })
  }))
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} candidate={{ total_trades: 55 }} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Ver operaciones' }))
  expect(await screen.findByRole('status', { name: 'Sin desglose' })).toBeInTheDocument()
  expect(screen.queryByText('0,0%')).not.toBeInTheDocument()
  expect(screen.queryByText('+0,00')).not.toBeInTheDocument()
  expect(screen.queryByText('55 trades')).not.toBeInTheDocument()
})

it('keeps an independent full-window approval visible when historical metrics are missing', async () => {
  const approved = { ...detail, fitness_json: { ...detail.fitness_json, replay_approval: { verdict: 'APPROVED', checks: [], date_from: '2026-03-01', date_to: '2026-03-10' } } }
  vi.stubGlobal('fetch', vi.fn(async () => response(approved)))
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} badge="Validada" candidate={{ result_class: 'VALIDATED' }} />)
  expect(await screen.findByText('Evidencia histórica no disponible')).toBeInTheDocument()
  expect(screen.getByText('APROBADA · Replay completo')).toBeInTheDocument()
})

it('shows actual and legacy milestone windows in the Replay evidence', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => response(detail)))
  const view = render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} candidate={{ replay_trades: 12 }}
    designWindow={{ from: '2026-09-02', to: '2026-10-05' }}
    holdoutWindow={{ from: '2026-10-06', to: '2026-10-12' }} />)
  const evidence = await screen.findByRole('region', { name: 'Replay Nautilus (fresco)' })
  expect(evidence).toHaveTextContent('Ventana de diseño: 2026-09-02 → 2026-10-05')
  expect(evidence).toHaveTextContent('Holdout: 2026-10-06 → 2026-10-12')
  view.rerender(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} candidate={{}} designWindow={{ date_from: '2026-01-01', date_to: '2026-01-31' }} />)
  expect(evidence).toHaveTextContent('Ventana de diseño: 2026-01-01 → 2026-01-31')
  expect(evidence).toHaveTextContent('Holdout: No disponible')
})

it('loads search risk for the selected candidate', async () => {
  const fetcher = vi.fn(async (url: string) => response(url.endsWith('/search-risk') ? {
    attempts: { iterations: 1, candidates: 1, rejections: {} },
    robustness: { fase_c: 'missing', wfo_oos: 'missing', dsr: 'missing', pbo: 'missing' },
    sample_warnings: [], replay_approval: 'missing',
  } : detail))
  vi.stubGlobal('fetch', fetcher)
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} />)
  expect(await screen.findByText(/Fase C: sin evidencia/)).toBeInTheDocument()
  expect(fetcher).toHaveBeenCalledWith('/api/generator/strategies/42/search-risk')
})

it('maps persisted flat fitness metrics and leaves missing exit statistics unknown', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => response(detail)))
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} />)
  await screen.findByRole('button', { name: 'Guardar estrategia' })
  expect(screen.getByText('Operación media').parentElement).toHaveTextContent('$2,50')
  expect(screen.getByText('Ratio de pago').parentElement).toHaveTextContent('1,80')
  expect(screen.getByText('WR —')).toBeInTheDocument()
  expect(screen.getByText('PnL —')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'YAML' }))
  expect(screen.getByText('name: Alpha')).toBeInTheDocument()
})

it('shows the server save rejection message and allows a later retry without duplicate requests', async () => {
  const fetcher = vi.fn(async (url: string) => response(url.endsWith('/save')
    ? { detail: { error: 'REPLAY_APPROVAL_REJECTED', message: 'PF does not meet the operator filter' } } : detail,
    url.endsWith('/save') ? 422 : 200))
  vi.stubGlobal('fetch', fetcher)
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} showDetails={false} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Guardar estrategia' }))
  await waitFor(() => expect(useGeneratorStore.getState().toast).toEqual({
    msg: 'PF does not meet the operator filter', type: 'error' }))
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/save'))).toHaveLength(1)
  await waitFor(() => expect(screen.getByRole('button', { name: 'Guardar estrategia' })).toBeEnabled())
})

it('launches the public Replay API with persisted owning-run identity, dates and faithful mode', async () => {
  let promoted = false
  const fetcher = vi.fn(async (url: string, _options?: RequestInit) => {
    if (url.endsWith('/research')) return promoted ? response({ hypothesis_id: 'after-replay', research: {}, yaml: {}, screening: {}, fresh_replay: {} }) : response({}, 404)
    if (url.endsWith('/replay-approval-preflight')) return response({ ready: true })
    if (url === '/api/generator/strategies/42') return response(detail)
    if (url === '/api/generator/runs/owning-run') return response({
      date_from: '2026-03-01', date_to: '2026-03-10', initial_capital: 250, leverage: 2 })
    if (url === '/api/nautilus/backtest/run') return response({ run_id: 'fresh' })
    if (url.endsWith('/fresh/status')) return response({ status: 'done' })
    if (url.endsWith('/42/promote')) { promoted = true; return response({ replay_approval: { verdict: 'APPROVED', checks: [] } }) }
    throw new Error('Unexpected mocked request: ' + url)
  })
  vi.stubGlobal('fetch', fetcher)
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} showDetails={false} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Validar con Replay completo' }))
  expect(await screen.findByText('APROBADA · Replay completo')).toBeInTheDocument()
  expect(await screen.findByText(/after-replay/)).toBeInTheDocument()
  const launch = fetcher.mock.calls.find(([url]) => url === '/api/nautilus/backtest/run')
  expect(launch).toBeDefined()
  expect(JSON.parse(launch![1]!.body as string)).toMatchObject({
    yaml_content: 'name: Alpha', date_from: '2026-03-01', date_to: '2026-03-10',
    capital: 250, leverage: 2, execution_mode: 'nautilus_trade_fill', cache_mode: 'none' })
  const promote = fetcher.mock.calls.find(([url]) => url.endsWith('/42/promote'))
  expect(JSON.parse(promote![1]!.body as string)).toEqual({ nautilus_run_id: 'fresh' })
  expect(fetcher.mock.calls.filter(([url]) => url === '/api/nautilus/backtest/run')).toHaveLength(1)
})

it.each([
  { id: 43, run_id: 'owning-run' },
  { id: 42, run_id: 'foreign' },
  { id: 42 },
  { run_id: 'owning-run' },
])('fails closed for missing or mismatched identities %#', async (identity) => {
  const fetcher = vi.fn(async () => response({ ...detail, ...identity, id: identity.id, run_id: identity.run_id }))
  vi.stubGlobal('fetch', fetcher)
  render(<CandidateDetailPanel strategyId={42} expectedRunId="owning-run" />)
  expect(await screen.findByText(/detalle.*no disponible/i)).toBeInTheDocument()
  expect(screen.queryByText('Alpha')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /guardar|validar|yaml|operaciones/i })).not.toBeInTheDocument()
  expect(fetcher.mock.calls.filter(([, options]: any) => options?.method === 'POST')).toHaveLength(0)
})

it('hides old detail immediately when the selected identity changes and ignores delayed responses', async () => {
  let finish!: (value: Response) => void
  const pending = new Promise<Response>(resolve => { finish = resolve })
  vi.stubGlobal('fetch', vi.fn((url: string) => url === '/api/generator/strategies/43' ? pending : Promise.resolve(response(detail))))
  const view = render(<CandidateDetailPanel strategyId={42} expectedRunId="owning-run" />)
  await screen.findByRole('button', { name: 'Guardar estrategia' })
  view.rerender(<CandidateDetailPanel strategyId={43} expectedRunId="next-run" />)
  expect(screen.queryByText('Alpha')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /guardar|validar|yaml|operaciones/i })).not.toBeInTheDocument()
  finish(response({ id: 43, run_id: 'next-run', strategy_name: 'Beta' }))
  expect(await screen.findByRole('heading', { name: 'Beta' })).toBeInTheDocument()
})

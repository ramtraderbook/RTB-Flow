import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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

it('navigates the detail tabs by keyboard while keeping evidence visible', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => response(detail)))
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} />)
  const summary = await screen.findByRole('tab', { name: 'Resumen' })
  expect(summary).toHaveAttribute('aria-selected', 'true')
  const validatedHelp = screen.getByRole('button', { name: 'Ayuda: VALIDATED' })
  expect(screen.queryByText('VALIDATED: Replay fresco acotado; no implica aprobación ni rentabilidad.')).not.toBeInTheDocument()
  fireEvent.focus(validatedHelp)
  expect(screen.getByRole('tooltip')).toHaveTextContent('VALIDATED: Replay fresco acotado; no implica aprobación ni rentabilidad.')
  fireEvent.blur(validatedHelp)
  expect(screen.getByRole('table', { name: 'Comparación de métricas' })).toBeVisible()
  fireEvent.keyDown(summary, { key: 'ArrowRight' })
  expect(screen.getByRole('tab', { name: 'Aprobación y riesgo' })).toHaveFocus()
  expect(within(screen.getByRole('tabpanel', { name: 'Aprobación y riesgo' })).getByRole('button', { name: 'Validar con Replay completo' })).toBeVisible()
  fireEvent.keyDown(document.activeElement!, { key: 'ArrowRight' })
  expect(screen.getByRole('tab', { name: 'YAML' })).toHaveFocus()
  expect(screen.getByText('name: Alpha')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'Ver YAML' }))
  expect(screen.getByRole('tab', { name: 'YAML' })).toHaveAttribute('aria-selected', 'true')
})

it('starts Replay from the header and disables both entry points while it runs', async () => {
  let finish!: (value: Response) => void
  const pending = new Promise<Response>(resolve => { finish = resolve })
  const fetcher = vi.fn((url: string) => url.endsWith('/replay-approval-preflight') ? pending : Promise.resolve(response(detail)))
  vi.stubGlobal('fetch', fetcher)
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} />)
  const header = (await screen.findByRole('heading', { name: 'Alpha' })).closest('header')!
  const validate = within(header).getByRole('button', { name: 'Validar con Replay completo' })
  expect(validate).toBeEnabled()
  fireEvent.click(validate)
  await waitFor(() => expect(validate).toBeDisabled())
  fireEvent.click(screen.getByRole('tab', { name: 'Aprobación y riesgo' }))
  expect(within(screen.getByRole('tabpanel', { name: 'Aprobación y riesgo' })).getByRole('button', { name: 'Validar con Replay completo' })).toBeDisabled()
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/replay-approval-preflight'))).toHaveLength(1)
  finish(response({ ready: false }))
  await waitFor(() => expect(validate).toBeEnabled())
})

it('separates screening, bounded replay and missing holdout evidence', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => response(detail)))
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} candidate={{ replay_trades: 12 }} replayMetrics={{ profit_factor: 1.25 }} />)
  const table = await screen.findByRole('table', { name: 'Comparación de métricas' })
  expect(table).toHaveTextContent('Cribado aprox.')
  expect(table).toHaveTextContent('Replay acotado')
  expect(table).toHaveTextContent('Replay holdout')
  expect(table).toHaveTextContent('1,25')
  expect(table).toHaveTextContent('Sin datos')
  expect(screen.getByText('Sin datos · requiere backend')).toBeInTheDocument()
})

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
  expect(evidence).toHaveTextContent('Holdout: Sin datos')
})

it('expone la explicación cuando falta evidencia de riesgo', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => response(detail)))
  render(<CandidateDetailPanel expectedRunId="owning-run" strategyId={42} />)
  await screen.findByRole('button', { name: 'Guardar estrategia' })
  fireEvent.click(screen.getByRole('tab', { name: 'Aprobación y riesgo' }))
  const full = 'Riesgo de búsqueda: sin evidencia disponible.'
  expect(screen.queryByText(full)).not.toBeInTheDocument()
  expect(screen.getByText('Riesgo de búsqueda: sin evidencia')).toBeVisible()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Riesgo de búsqueda' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent(full)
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
  expect(screen.getByText('Avg Trade').parentElement).toHaveTextContent('$2,50')
  expect(screen.getByText('Payout Ratio').parentElement).toHaveTextContent('1,80')
  expect(screen.getByText('WR —')).toBeInTheDocument()
  expect(screen.getByText('PnL —')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'YAML' }))
  expect(screen.getAllByText('name: Alpha').some(node => node.closest('.gen-reasoning-detail'))).toBe(true)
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

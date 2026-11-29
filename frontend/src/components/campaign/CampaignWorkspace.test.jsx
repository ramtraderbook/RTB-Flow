import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, waitFor, within, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import CampaignPage from '../../pages/CampaignPage'

const sha = 'a'.repeat(64)
const config = { config_id: 'config-1', strategy_id: 'Café BTC/alpha', yaml_sha256: sha,
  symbol: 'BTCUSDT', primary_timeframe: '15m', entry_cadence: '5m', link_status: 'REQUESTED_UNVERIFIED' }
const execution = { campaign_id: 'camp-1', candidate_id: 'cand-1', state: 'IDEA',
  latest_gate: null, configurations: [config], integrity_checked: false }
const result = { ...execution, kind: 'gate_attempt', gate_result_id: 7, gate_id: 'wfo',
  verdict: 'INCONCLUSIVE', currentness: 'unknown', candidate_outcome: null }
const library = [{ strategy_id: config.strategy_id, versions: [{ yaml_sha256: sha,
  configurations: [{ ...config, links: [{ campaign_id: 'camp-1', candidate_id: 'cand-1', status: 'REQUESTED_UNVERIFIED' }] }] }] }]
const response = (body, status = 200) => ({ ok: status < 400, status, json: async () => body })
function setup(overrides = {}) {
  const payloads = { executions: [execution], results: [result], library,
    report: { campaign_id: 'camp-1', candidate_id: 'cand-1', current_state: 'IDEA', stages: [] },
    'run-report': { campaign_id: 'camp-1', candidate_id: 'cand-1', is_from: '2026-01-01', is_to: '2026-01-31',
      oos_status: 'reserved', in_sample_metrics: null, unsatisfiable_risk_skips: 'not_modeled',
      inferred_parameters_json: null, inferred_parameters_approved: false, owner_approval_ts_ms: null, minted_yaml_sha256: null },
    transitions: [], ...overrides }
  vi.stubGlobal('fetch', vi.fn(input => {
    const url = new URL(input, 'http://localhost')
    const parts = url.pathname.split('/')
    const paged = parts.at(-1) === 'page'
    const body = payloads[parts.at(paged ? -2 : -1)] ?? []
    return Promise.resolve(response(paged ? { items: body, page: 1, page_size: 25, total: body.length, total_pages: body.length ? 1 : 0 } : body))
  }))
  return userEvent.setup()
}
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

it('shows execution state, precise request identity and lazy stage details without writing', async () => {
  const user = setup()
  render(<CampaignPage />)
  expect(await screen.findByText('cand-1')).toBeInTheDocument()
  expect(screen.getByText(/Índice de estado; no certifica evidencia/)).toBeInTheDocument()
  expect(screen.getByText(/Sin intentos de etapa registrados/)).toBeInTheDocument()
  expect(globalThis.fetch.mock.calls).toHaveLength(1)
  await user.click(screen.getByText(/Configuración config-1/))
  expect(screen.getByText(/Entradas: 5m/)).toBeInTheDocument()
  expect(screen.getByText(/REQUESTED_UNVERIFIED/)).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Ver evidencia de cand-1' }))
  await screen.findByRole('heading', { name: 'Evidencia de cand-1' })
  await waitFor(() => expect(globalThis.fetch.mock.calls).toHaveLength(4))
  expect(globalThis.fetch.mock.calls.some(([url]) => String(url).endsWith('/performance'))).toBe(false)
  expect(globalThis.fetch.mock.calls.every(([, options]) => !options || options.method === 'GET')).toBe(true)
})

it('uses keyboard-operable section navigation and never presents a historical attempt as final', async () => {
  const user = setup()
  render(<CampaignPage />)
  const button = await screen.findByRole('button', { name: 'Resultados' })
  button.focus()
  await user.keyboard('{Enter}')
  expect(await screen.findByText(/Intento histórico #7/)).toBeInTheDocument()
  expect(screen.getByText(/Vigencia desconocida; no es resultado final/)).toBeInTheDocument()
  expect(button).toHaveAttribute('aria-pressed', 'true')
  expect(screen.queryByText('Aprobado para paper')).not.toBeInTheDocument()
})

it('keeps terminal paper outcomes separate from historical attempts', async () => {
  const user = setup({ results: [{ ...execution, kind: 'candidate_result', candidate_outcome: 'APPROVED_FOR_PAPER' }, result] })
  render(<CampaignPage />)
  await user.click(screen.getByRole('button', { name: 'Resultados' }))
  expect(await screen.findByText('APPROVED_FOR_PAPER', { selector: '.campaign-record-state p' })).toBeInTheDocument()
  expect(screen.getByText(/Intento histórico #7/)).toBeInTheDocument()
  expect(screen.getByText(/No arma paper, testnet ni real/)).toBeInTheDocument()
})

it('exports only an encoded immutable version and exposes associated evaluations', async () => {
  const user = setup()
  render(<CampaignPage />)
  await user.click(screen.getByRole('button', { name: 'Biblioteca' }))
  expect(await screen.findByText(config.strategy_id)).toBeInTheDocument()
  const link = screen.getByRole('link', { name: 'Descargar YAML exacto' })
  expect(link.getAttribute('href')).toContain('/library/Caf%C3%A9%20BTC%2Falpha/versions/'+sha+'/yaml')
  expect(link).toHaveAttribute('download', sha+'.yaml')
  expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  await user.click(screen.getByRole('button', { name: 'Ver evidencia de cand-1' }))
  await screen.findByRole('heading', { name: 'Evidencia de cand-1' })
})

it('keeps the complete version hash in keyboard-operable technical details without changing export identity', async () => {
  const user = setup()
  render(<CampaignPage />)
  await user.click(screen.getByRole('button', { name: 'Biblioteca' }))
  await screen.findByText(config.strategy_id)
  const hash = screen.getByText(sha)
  expect(hash.closest('details')).not.toBeNull()
  expect(hash).not.toBeVisible()
  const summary = screen.getByText('Identidad SHA-256')
  summary.focus()
  await user.keyboard('{Enter}')
  // jsdom does not implement the native summary keyboard toggle; the browser
  // check covers Enter. Click verifies the same disclosure through the DOM.
  if (!hash.closest('details').open) await user.click(summary)
  expect(hash).toBeVisible()
  expect(hash.textContent).toBe(sha)
  expect(screen.getByRole('link', { name: 'Descargar YAML exacto' })).toHaveAttribute('download', sha + '.yaml')
  expect(globalThis.fetch.mock.calls).toHaveLength(2)
})

it.each([404, 409, 503])('shows %s explicitly and retries the failed read', async status => {
  const user = setup()
  globalThis.fetch.mockResolvedValueOnce(response({ detail: 'controlled refusal' }, status))
  render(<CampaignPage />)
  expect(await screen.findByRole('alert')).toHaveTextContent(String(status))
  await user.click(screen.getByRole('button', { name: 'Reintentar' }))
  expect(await screen.findByText('cand-1')).toBeInTheDocument()
})

it('refreshes without polling and ignores late responses from a previous section', async () => {
  const user = setup()
  let finishOld
  globalThis.fetch.mockImplementationOnce(() => new Promise(resolve => { finishOld = resolve }))
  render(<CampaignPage />)
  expect(await screen.findByText(/Cargando ejecuciones/)).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Resultados' }))
  await screen.findByText(/Intento histórico #7/)
  await act(async () => finishOld(response([{ ...execution, candidate_id: 'stale-candidate' }])))
  expect(screen.queryByText('stale-candidate')).not.toBeInTheDocument()
  const before = globalThis.fetch.mock.calls.length
  await user.click(screen.getByRole('button', { name: 'Actualizar' }))
  await screen.findByText(/Intento histórico #7/)
  expect(globalThis.fetch.mock.calls).toHaveLength(before + 1)
})

it('distinguishes empty collections and offers no trading action', async () => {
  const user = setup({ executions: [], results: [], library: [] })
  render(<CampaignPage />)
  expect(await screen.findByText('No hay ejecuciones registradas.')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Resultados' }))
  expect(await screen.findByText('No hay resultados registrados.')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Biblioteca' }))
  expect(await screen.findByText('No hay estrategias registradas.')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /aprobar|ejecutar|operar|crear/i })).not.toBeInTheDocument()
})

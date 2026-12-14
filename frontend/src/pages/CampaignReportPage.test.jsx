import { it, expect, vi, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import CampaignReportPage from './CampaignReportPage'
import { reportUrl } from '../components/campaign/reportUrl'

const stage = { gate_id: 'wfo', present: true, verdict: 'INCONCLUSIVE', gate_result_id: 0,
  artifact_path: null, artifact_sha256: null, produced_at_ms: 0, linked_to_transition: false,
  details: {}, integrity_checked: false }
const report = { campaign_id: 'camp 1', candidate_id: 'cand-1', current_state: 'IDEA', stages: [stage] }
const run = { campaign_id: 'camp 1', candidate_id: 'cand-1', is_from: '2026-01-01', is_to: '2026-01-31',
  oos_status: 'reserved', in_sample_metrics: {}, unsatisfiable_risk_skips: 'not_modeled',
  inferred_parameters_json: null, inferred_parameters_approved: false, owner_approval_ts_ms: 0, minted_yaml_sha256: 'a'.repeat(64) }
function setup(overrides = {}, search = '') {
  const data = { report, 'run-report': run, transitions: [], performance: { campaign_id: 'camp 1', candidate_id: 'cand-1', replay: null, wfo: null, oos: null }, ...overrides }
  vi.stubGlobal('fetch', vi.fn(async url => {
    const name = String(url).split('/').pop()
    return { ok: true, status: 200, json: async () => data[name] }
  }))
  render(<MemoryRouter initialEntries={[reportUrl('camp 1', 'cand-1') + search]}><Routes>
    <Route path="/campaigns/:campaignId/candidates/:candidateId/report" element={<CampaignReportPage />} />
  </Routes></MemoryRouter>)
  return userEvent.setup()
}
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

it('loads the exact evaluation by shareable URL and organizes real evidence without invented series', async () => {
  setup()
  await screen.findByRole('heading', { name: 'Informe de cand-1' })
  await waitFor(() => expect(fetch.mock.calls).toHaveLength(4))
  expect(fetch.mock.calls.every(([url]) => String(url).includes('/camp%201/candidates/cand-1/'))).toBe(true)
  for (const title of ['El recorrido del balance', 'Folds walk-forward', 'Sensibilidad y Monte Carlo', 'Escenarios de robustez', 'OOS', 'Evidencia y límites de lectura']) {
    expect(screen.getByRole('heading', { name: title })).toBeInTheDocument()
  }
  expect(await screen.findByText(/Curva de equity: No disponible/)).toBeInTheDocument()
  expect(screen.getByText(/Ausencia explícita, no ceros/)).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Volver a resultados' })).toHaveAttribute('href', '/campaigns?view=results')
  expect(document.querySelector('h1')).toHaveFocus()
  expect(fetch.mock.calls.every(([, options]) => !options || options.method === 'GET')).toBe(true)
})

it('connects dossier navigation and the real report projections', async () => {
  setup({ report: { ...report, stages: [{ ...stage, gate_id: 'true_wfo', details: { rule: 'true-wfo-v1', verdict: 'PASS', selection_trials: 4, folds: [{ train_window: ['2020-01-01', '2020-01-10'], forward_window: ['2020-01-11', '2020-01-15'], selected_point_id: 'p0001', forward: {} }] } }] },
    'run-report': { ...run, search_cost: { validation_runs: 3 }, monte_carlo: { method: 'moving_block', models: { native: { verdict: 'PASS', funding_stress: 'applied', stats: {} } } }, observability: { events: [{ kind: 'verdict', stage: 'replay', payload: { reason: 'complete' }, at_ms: 1000 }], alerts: [] } } })
  await screen.findAllByText('p0001')
  expect(document.querySelector('#report-true-wfo')).toHaveTextContent('p0001')
  expect(document.querySelector('#report-monte-carlo')).toHaveTextContent('moving_block')
  expect(document.querySelector('#report-observability')).toHaveTextContent('complete')
  for (const [title, id] of [['True WFO', 'true-wfo'], ['Monte Carlo', 'monte-carlo'], ['Observabilidad', 'observability']]) expect(screen.getByRole('link', { name: title })).toHaveAttribute('href', `#report-${id}`)
})

it('preserves table layout when returning to results', async () => {
  setup({}, '?layout=table')
  expect(screen.getByRole('link', { name: 'Volver a resultados' })).toHaveAttribute('href', '/campaigns?view=results&layout=table')
  expect(await screen.findByText(/ventana reservada sellada/)).toBeInTheDocument()
})

it('uses a same-origin results referrer when layout is not in the report URL', async () => {
  vi.spyOn(document, 'referrer', 'get').mockReturnValue(`${window.location.origin}/campaigns?view=results&layout=table`)
  setup()
  await screen.findByText(/ventana reservada sellada/)
  expect(screen.getByRole('link', { name: 'Volver a resultados' })).toHaveAttribute('href', '/campaigns?view=results&layout=table')
})

it('keeps independent failures visible without discarding the available run report', async () => {
  const user = setup()
  fetch.mockImplementation(async url => String(url).endsWith('/report')
    ? { ok: false, status: 409, json: async () => ({ detail: 'evidence refused' }) }
    : { ok: true, status: 200, json: async () => String(url).endsWith('/run-report') ? run : String(url).endsWith('/performance') ? { campaign_id: 'camp 1', candidate_id: 'cand-1', replay: null, wfo: null, oos: null } : [] })
  expect((await screen.findAllByRole('alert'))[0]).toHaveTextContent('409')
  expect(await screen.findByTestId('unsatisfiable-risk-skips')).toHaveTextContent('not_modeled')
  const before = fetch.mock.calls.length
  await user.click(screen.getByRole('button', { name: 'Actualizar informe' }))
  await waitFor(() => expect(fetch.mock.calls.length).toBe(before + 4))
})

it('keeps sensitivity and evidence available when performance fails', async () => {
  setup()
  fetch.mockImplementation(async url => String(url).endsWith('/performance')
    ? { ok: false, status: 503, json: async () => ({ detail: 'offline' }) }
    : { ok: true, status: 200, json: async () => String(url).endsWith('/run-report') ? run : String(url).endsWith('/report') ? report : [] })
  expect(await screen.findByRole('alert')).toHaveTextContent('503')
  expect(screen.getByRole('heading', { name: 'Sensibilidad y Monte Carlo' })).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: 'Evidencia y límites de lectura' })).toBeInTheDocument()
})

it('refuses mismatched identity and never renders reserved OOS values', async () => {
  setup({ report: { ...report, candidate_id: 'another', stages: [{ ...stage, details: { pnl: 999999 } }] },
    'run-report': { ...run, in_sample_metrics: { oos_from: '2099-12-24', observed: 0 } } })
  expect(await screen.findByRole('alert', { name: 'Identidad del informe' })).toHaveTextContent('no corresponde')
  await waitFor(() => expect(screen.getByTestId('unsatisfiable-risk-skips')).toBeInTheDocument())
  expect(screen.queryByText('999999')).not.toBeInTheDocument()
  expect(document.body.textContent).not.toContain('2099-12-24')
})

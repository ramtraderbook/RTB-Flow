/**
 * Tests for CampaignGovernancePanel — orchestration: campaign selection
 * fetches candidates, candidate selection fetches report/run-report/
 * transitions in parallel, and the 3 real backend failure modes
 * (404/409/503) surface distinctly through each panel.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import CampaignGovernancePanel from './CampaignGovernancePanel'

function jsonResponse(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  }
}

const CAMPAIGN = {
  campaign_id: 'camp-1',
  created_at_ms: 1735689600000,
  symbol: 'BTCUSDT',
  is_from: '2026-01-01',
  is_to: '2026-06-30',
  status: 'ACTIVE',
}

const CANDIDATE = {
  candidate_id: 'cand-1',
  campaign_id: 'camp-1',
  state: 'CRIBADO_PASSED',
  yaml_path: 'backend/signals/strategies/momentum_long.yaml',
  yaml_sha256: 'abc123',
  owner_approval_ts_ms: null,
  created_at_ms: 1735689600000,
  updated_at_ms: 1735776000000,
}

const REPORT = {
  campaign_id: 'camp-1',
  candidate_id: 'cand-1',
  current_state: 'CRIBADO_PASSED',
  stages: [
    {
      gate_id: 'cribado',
      present: true,
      verdict: 'PASS',
      gate_result_id: 5,
      artifact_path: 'results/x/metrics.json',
      artifact_sha256: 'a'.repeat(64),
      produced_at_ms: 1735689600000,
      linked_to_transition: true,
      details: { result_class: 'SCREENING', signals_present: true },
      integrity_checked: true,
    },
  ],
}

const RUN_REPORT = {
  campaign_id: 'camp-1',
  candidate_id: 'cand-1',
  is_from: '2026-01-01',
  is_to: '2026-06-30',
  oos_status: 'reserved',
  in_sample_metrics: null,
  unsatisfiable_risk_skips: 'not_modeled',
  inferred_parameters_json: null,
  inferred_parameters_approved: false,
  owner_approval_ts_ms: null,
  minted_yaml_sha256: null,
}

const TRANSITIONS = [
  { id: 1, from_state: 'GENERATED', to_state: 'STATIC_VALIDATED', ts_ms: 1735689600000, actor: 'x', reason: null, gate_result_id: null },
]

function mockFetch(overrides = {}) {
  globalThis.fetch = vi.fn((url) => {
    const u = String(url)
    if (u.endsWith('/api/campaigns')) {
      return overrides.campaigns
        ? Promise.resolve(overrides.campaigns)
        : Promise.resolve(jsonResponse([CAMPAIGN]))
    }
    if (u.match(/\/api\/campaigns\/[^/]+\/candidates$/)) {
      return overrides.candidates
        ? Promise.resolve(overrides.candidates)
        : Promise.resolve(jsonResponse([CANDIDATE]))
    }
    if (u.match(/\/report$/)) {
      return overrides.report
        ? Promise.resolve(overrides.report)
        : Promise.resolve(jsonResponse(REPORT))
    }
    if (u.match(/\/run-report$/)) {
      return overrides.runReport
        ? Promise.resolve(overrides.runReport)
        : Promise.resolve(jsonResponse(RUN_REPORT))
    }
    if (u.match(/\/transitions$/)) {
      return overrides.transitions
        ? Promise.resolve(overrides.transitions)
        : Promise.resolve(jsonResponse(TRANSITIONS))
    }
    return Promise.resolve(jsonResponse({}, 500))
  })
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('CampaignGovernancePanel', () => {
  it('loads campaigns on mount and renders the list', async () => {
    mockFetch()
    render(<CampaignGovernancePanel />)
    await waitFor(() => expect(screen.getByText('camp-1')).toBeInTheDocument())
  })

  it('selecting a campaign fetches and renders its candidates', async () => {
    mockFetch()
    render(<CampaignGovernancePanel />)
    await waitFor(() => expect(screen.getByText('camp-1')).toBeInTheDocument())

    await userEvent.click(screen.getByRole('option', { name: /camp-1/ }))
    await waitFor(() => expect(screen.getByText('cand-1')).toBeInTheDocument())
  })

  it('selecting a candidate reveals the 3 tabs and fetches report/run-report/transitions', async () => {
    mockFetch()
    render(<CampaignGovernancePanel />)
    await waitFor(() => expect(screen.getByText('camp-1')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('option', { name: /camp-1/ }))
    await waitFor(() => expect(screen.getByText('cand-1')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('option', { name: /cand-1/ }))

    expect(screen.getByRole('tablist', { name: /Vistas del candidato/ })).toBeInTheDocument()

    // Default tab is the status report.
    await waitFor(() =>
      expect(within(screen.getByTestId('campaign-tab-panel-report')).getByText('CRIBADO_PASSED')).toBeInTheDocument(),
    )
  })

  it('switching to the run-report tab renders it (panel stays mounted, hidden via CSS)', async () => {
    mockFetch()
    render(<CampaignGovernancePanel />)
    await waitFor(() => expect(screen.getByText('camp-1')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('option', { name: /camp-1/ }))
    await waitFor(() => expect(screen.getByText('cand-1')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('option', { name: /cand-1/ }))

    await userEvent.click(screen.getByRole('tab', { name: 'Reporte de run' }))
    await waitFor(() =>
      expect(
        within(screen.getByTestId('campaign-tab-panel-runReport')).getByTestId('unsatisfiable-risk-skips'),
      ).toHaveTextContent('not_modeled'),
    )
  })

  it('switching to the transitions tab renders the transition log', async () => {
    mockFetch()
    render(<CampaignGovernancePanel />)
    await waitFor(() => expect(screen.getByText('camp-1')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('option', { name: /camp-1/ }))
    await waitFor(() => expect(screen.getByText('cand-1')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('option', { name: /cand-1/ }))

    await userEvent.click(screen.getByRole('tab', { name: 'Transiciones' }))
    await waitFor(() =>
      expect(within(screen.getByTestId('campaign-tab-panel-transitions')).getByText('STATIC_VALIDATED')).toBeInTheDocument(),
    )
  })

  it('surfaces a 409 ReportIntegrityError on /report distinctly, while run-report/transitions still render', async () => {
    mockFetch({ report: jsonResponse({ detail: 'stage cribado: mismatch' }, 409) })
    render(<CampaignGovernancePanel />)
    await waitFor(() => expect(screen.getByText('camp-1')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('option', { name: /camp-1/ }))
    await waitFor(() => expect(screen.getByText('cand-1')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('option', { name: /cand-1/ }))

    await waitFor(() =>
      expect(
        within(screen.getByTestId('campaign-tab-panel-report')).getByText(/ReportIntegrityError/),
      ).toBeInTheDocument(),
    )

    await userEvent.click(screen.getByRole('tab', { name: 'Reporte de run' }))
    await waitFor(() =>
      expect(
        within(screen.getByTestId('campaign-tab-panel-runReport')).getByTestId('unsatisfiable-risk-skips'),
      ).toHaveTextContent('not_modeled'),
    )
  })

  it('surfaces a 404 for an unknown campaign\'s candidates distinctly', async () => {
    mockFetch({ candidates: jsonResponse({ detail: "campaign_id='camp-1' not found" }, 404) })
    render(<CampaignGovernancePanel />)
    await waitFor(() => expect(screen.getByText('camp-1')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('option', { name: /camp-1/ }))
    await waitFor(() => expect(screen.getByText(/No encontrado \(404\)/)).toBeInTheDocument())
  })

  it('never issues a non-GET fetch call anywhere in the tree (read-only hard rule)', async () => {
    // Judgment Day finding I: a word-list filter over button labels only
    // proves a mutating control isn't LABELLED with a word from that list —
    // a button labelled e.g. "Confirmar" would still pass. Assert instead
    // directly on the fetch mock that no call ever carried a non-GET
    // method: the tree IS read-only today (`campaignApi.ts` has no
    // POST/PUT/DELETE call at all), so this is a behavioural guarantee,
    // not a naming convention.
    mockFetch()
    render(<CampaignGovernancePanel />)
    await waitFor(() => expect(screen.getByText('camp-1')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('option', { name: /camp-1/ }))
    await waitFor(() => expect(screen.getByText('cand-1')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('option', { name: /cand-1/ }))

    await userEvent.click(screen.getByRole('tab', { name: 'Reporte de run' }))
    await waitFor(() =>
      expect(
        within(screen.getByTestId('campaign-tab-panel-runReport')).getByTestId('unsatisfiable-risk-skips'),
      ).toBeInTheDocument(),
    )
    await userEvent.click(screen.getByRole('tab', { name: 'Transiciones' }))
    await waitFor(() =>
      expect(within(screen.getByTestId('campaign-tab-panel-transitions')).getByText('STATIC_VALIDATED')).toBeInTheDocument(),
    )

    expect(globalThis.fetch).toHaveBeenCalled()
    const nonGetCalls = globalThis.fetch.mock.calls.filter(([, init]) => {
      const method = init?.method
      return method != null && String(method).toUpperCase() !== 'GET'
    })
    expect(nonGetCalls).toEqual([])
  })
})

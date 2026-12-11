import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import CampaignWorkspace from './CampaignWorkspace'
import ResultsTable from './ResultsTable'

const rows = [
  { kind: 'candidate_result', campaign_id: 'camp', candidate_id: 'winner', candidate_outcome: 'CANDIDATE_REJECTED', configurations: [], summary: { replay_verdict: 'PASS', total_trades: 12, total_pnl: 1234.5, total_pnl_haircut: 1100.25, total_pnl_pct: 12, profit_factor: 1.5, win_rate: 60, max_drawdown_pct: 5, sharpe_ratio: 1.2, window_from: '2026-01-01', window_to: '2026-02-01', stages: { replay: 'PASS' } } },
  { kind: 'candidate_result', campaign_id: 'camp', candidate_id: 'missing', candidate_outcome: null, configurations: [], summary: null, summary_error: 'integrity' },
  { kind: 'gate_attempt', campaign_id: 'camp', candidate_id: 'old', gate_result_id: 7, gate_id: 'replay', verdict: 'FAIL', configurations: [] },
]

describe('Resultados table', () => {
  it('labels true WFO and Monte Carlo stages for their passed outcomes', () => {
    const results = ['TRUE_WFO_PASSED', 'MONTE_CARLO_PASSED'].map((outcome, i) => ({
      ...rows[0], candidate_id: `candidate-${i}`, candidate_outcome: outcome,
      summary: { ...rows[0].summary, stages: { true_wfo: 'PASS', monte_carlo: 'PASS', replay: 'PASS' } },
    }))
    render(<ResultsTable rows={results} />)
    expect(screen.getByText('TRUE_WFO_PASSED')).toBeInTheDocument()
    expect(screen.getByText('MONTE_CARLO_PASSED')).toBeInTheDocument()
    expect(screen.getAllByTitle('true_wfo: PASS')[0]).toHaveTextContent('True WFO')
    expect(screen.getAllByTitle('monte_carlo: PASS')[0]).toHaveTextContent('Monte Carlo')
    expect(screen.getAllByTitle('replay: PASS')[0]).toHaveTextContent('RPL')
  })
  it('switches and persists layout, and presents verified metrics and absence', async () => {
    window.history.replaceState({}, '', '/campaigns?view=results')
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ items: rows, page: 1, total: 3, total_pages: 1 }) })))
    render(<CampaignWorkspace />)
    await screen.findByText('winner')
    window.history.replaceState({}, '', '/campaigns')
    fireEvent.click(screen.getByRole('button', { name: 'Tabla' }))
    expect(new URLSearchParams(window.location.search).get('layout')).toBe('table')
    expect(new URLSearchParams(window.location.search).get('view')).toBe('results')
    expect(screen.getByRole('button', { name: 'Tabla' })).toHaveAttribute('aria-pressed', 'true')
    const table = screen.getByRole('table')
    expect(within(table).getByText('1.234,50 USD')).toBeInTheDocument()
    expect(within(table).getByTitle('replay: PASS')).toHaveTextContent('RPL')
    expect(within(table).getByRole('columnheader', { name: 'Replay' })).toBeInTheDocument()
    expect(within(table).getByRole('columnheader', { name: 'Resultado' })).toBeInTheDocument()
    expect(within(table).getByText('CANDIDATE_REJECTED', { selector: '.campaign-outcome-chip' })).toBeInTheDocument()
    const candidateCell = within(table).getByText('winner').closest('td')
    expect(within(candidateCell).getByRole('link', { name: 'Informe' })).toHaveAttribute('href', expect.stringContaining('layout=table'))
    expect(within(table).getByText('01/01–01/02/26')).toBeInTheDocument()
    expect(within(table).getAllByText('No disponible').length).toBeGreaterThan(0)
    expect(within(table).getByText(/integridad/i)).toBeInTheDocument()
    expect(within(table).getByText(/Intento histórico #7/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Tarjetas' }))
    expect(new URLSearchParams(window.location.search).has('layout')).toBe(false)
    vi.unstubAllGlobals()
  })
})

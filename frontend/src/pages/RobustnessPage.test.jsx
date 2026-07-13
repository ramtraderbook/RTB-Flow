/**
 * Integration/smoke test for RobustnessPage — renders the full page (error
 * boundary + RobustnessPanel) and drives a full launch -> poll -> done ->
 * render cycle against a mocked fetch, mirroring RobustnessPanel.test.jsx's
 * helpers/patterns.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import RobustnessPage from './RobustnessPage'

function _resultPayload(overrides = {}) {
  return {
    schema_version: 'familia_a/4',
    seed: 42,
    generated_at: '2026-07-04T00:00:00Z',
    run: {},
    bootstrap: {},
    montecarlo: {
      n_permutations: 10000,
      method: 'trade_order_permutation',
      null_sharpe_mean: 0.5,
      null_sharpe_std: 0.2,
      observed_sharpe: 1.1,
      percentile_rank: 92.3,
      p_value: 0.02,
      maxdd_p95: -0.15,
      maxdd_p99: -0.22,
    },
    overfit_stats: {
      n_trials: 42,
      sharpe_per_obs: 1.2,
      skew: -0.5,
      kurtosis: 3.1,
      dsr: 0.72,
      psr_benchmark: 0.55,
      pbo: 0.31,
      pbo_status: 'single_config_diagnostic',
      pbo_n_splits: 10,
    },
    whatif: {
      baseline_pnl_net: 1000,
      ex_worst_trade_pnl: 1200,
      ex_best_trade_pnl: 700,
      ex_top3_winners_pnl: 500,
      high_fee_pnl: 800,
      high_fee_multiplier: 2,
      missed_signal_pnl: 950,
      missed_fraction: 0.05,
    },
    ...overrides,
  }
}

function _mockFetch(routes) {
  return vi.fn(async (url, init) => {
    const path = typeof url === 'string' ? url : url.toString()
    for (const [pattern, handler] of Object.entries(routes)) {
      if (path.includes(pattern)) {
        const result = typeof handler === 'function' ? handler(path, init) : handler
        return {
          ok: result.ok ?? true,
          status: result.status ?? 200,
          json: async () => result.body ?? result,
        }
      }
    }
    throw new Error(`No mock for ${path}`)
  })
}

const POLL_INTERVAL_MS = 2000

let intervalCallback = null
beforeEach(() => {
  intervalCallback = null
  // See RobustnessPanel.test.jsx for why the delay filter is required:
  // testing-library's `waitFor` also calls the global `setInterval`
  // internally and would otherwise clobber this capture.
  vi.spyOn(globalThis, 'setInterval').mockImplementation((fn, delay) => {
    if (delay === POLL_INTERVAL_MS) intervalCallback = fn
    return 999
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('RobustnessPage (smoke)', () => {
  it('renders the panel and drives a full launch -> done -> render cycle', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': { job_id: 'rob_1', status: 'running' },
      '/api/robustness/status/rob_1': { job_id: 'rob_1', status: 'done', returncode: 0 },
      '/api/robustness/result/rob_1': _resultPayload(),
    })

    render(<RobustnessPage />)

    expect(screen.getByText('Análisis de robustez')).toBeInTheDocument()

    // A6 (judgment-day, RobustnessPanel): all three tabs are always mounted
    // (hidden via CSS, never unmounted) so a launched job survives a tab
    // switch — scope queries to the Familia A tab's container to avoid
    // ambiguous matches against the other two tabs' identical "Run" button.
    const familiaA = within(screen.getByTestId('tab-panel-familiaA'))

    await user.type(familiaA.getByPlaceholderText(/results\/momentum_long/), 'results/momentum_long')
    await user.type(familiaA.getByPlaceholderText('obligatorio'), '50')
    await user.click(familiaA.getByText('Ejecutar'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())

    await act(async () => {
      await intervalCallback()
    })

    expect(await familiaA.findByText('ROBUST')).toBeInTheDocument()
    expect(familiaA.getByText(/Resumen What-If/)).toBeInTheDocument()
    expect(familiaA.getByText(/estimación local/i)).toBeInTheDocument()
  })
})

/**
 * Tests for RobustnessPanel — launch form + poll state machine.
 *
 * Mocks:
 * - global.fetch → URL dispatcher for /api/robustness/run|status|result
 * - setInterval spy → captures polling callback so we can fire it manually,
 *   mirroring NautilusPanel.test.jsx's pattern (avoids vi.useFakeTimers()
 *   which breaks waitFor/findByText in @testing-library/react).
 *
 * Scoping note (A6, judgment-day): all three tabs (Familia A / WFO /
 * Scenarios) are now ALWAYS mounted simultaneously (hidden via CSS, not
 * unmounted — see RobustnessPanel.tsx) so a launched job's state survives a
 * tab switch. That means plain `screen.getByText('Run')` etc. are
 * AMBIGUOUS (each tab has its own "Run" button, its own "momentum_long"
 * placeholder, etc.) even before any tab switch happens. Every query below
 * is scoped with `within(screen.getByTestId('tab-panel-<tab>'))` to the
 * tab it actually targets.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import RobustnessPanel from './RobustnessPanel'

function familiaA() {
  return within(screen.getByTestId('tab-panel-familiaA'))
}
function wfoPanel() {
  return within(screen.getByTestId('tab-panel-wfo'))
}
function scenariosPanel() {
  return within(screen.getByTestId('tab-panel-scenarios'))
}

function _resultPayload(overrides = {}) {
  return {
    schema_version: 'familia_a/4',
    seed: 42,
    generated_at: '2026-07-04T00:00:00Z',
    run: {
      exit_model: 'native_bracket',
      execution_mode: 'nautilus_trade_fill',
      validation_status: 'VALIDATED',
    },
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
      sharpe: 1.2,
      skew: -0.5,
      kurtosis: 3.1,
      dsr: 0.72,
      psr_benchmark: 0.55,
      pbo: 0.31,
      pbo_status: 'computed',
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

async function fillForm(user, { sourceDir = 'results/momentum_long', nTrials = '50' } = {}) {
  const t = familiaA()
  if (sourceDir !== null) {
    await user.type(t.getByPlaceholderText(/results\/momentum_long/), sourceDir)
  }
  if (nTrials !== null) {
    await user.type(t.getByPlaceholderText('required'), nTrials)
  }
}

// Captured reference to the polling callback set by RobustnessPanel's
// setInterval, spied so we can fire ticks manually.
let intervalCallback = null
let clearIntervalSpy

const POLL_INTERVAL_MS = 2000

beforeEach(() => {
  intervalCallback = null
  // NOTE: @testing-library/dom's `waitFor` also calls the global `setInterval`
  // internally (its real-timers-vs-fake-timers guard check), which would
  // otherwise clobber `intervalCallback` with testing-library's own callback
  // AFTER the `await waitFor(...)` below resolves. Filter by the component's
  // known poll delay (2000ms) so only RobustnessPanel's real poll timer is
  // captured.
  vi.spyOn(globalThis, 'setInterval').mockImplementation((fn, delay) => {
    if (delay === POLL_INTERVAL_MS) intervalCallback = fn
    return 999
  })
  clearIntervalSpy = vi.spyOn(globalThis, 'clearInterval')
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('RobustnessPanel', () => {
  it('submitting without source_dir shows inline validation error, does NOT POST /run', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'rob_1', status: 'running' }
      },
    })

    render(<RobustnessPanel />)
    const t = familiaA()
    await user.type(t.getByPlaceholderText('required'), '50')
    await user.click(t.getByText('Run'))

    expect(t.getByText(/source_dir is required/)).toBeInTheDocument()
    expect(runCalls).toHaveLength(0)
  })

  it('submitting with n_trials=1 shows inline validation error, does NOT POST /run', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'rob_1', status: 'running' }
      },
    })

    render(<RobustnessPanel />)
    await fillForm(user, { nTrials: '1' })
    const t = familiaA()
    await user.click(t.getByText('Run'))

    expect(t.getByText(/n_trials must be >= 2/)).toBeInTheDocument()
    expect(runCalls).toHaveLength(0)
  })

  it('submitting with source_dir + n_trials POSTs /run with both fields', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'rob_1', status: 'running' }
      },
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Run'))

    await waitFor(() => {
      expect(runCalls).toHaveLength(1)
      expect(runCalls[0]).toMatchObject({
        source_dir: 'results/momentum_long',
        n_trials: 50,
      })
    })
  })

  it('running -> done fetches /result and renders VerdictBadge/OverfitStatsCard', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': { job_id: 'rob_1', status: 'running' },
      '/api/robustness/status/rob_1': { job_id: 'rob_1', status: 'done', returncode: 0 },
      '/api/robustness/result/rob_1': _resultPayload(),
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Run'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())

    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText('ROBUST')).toBeInTheDocument()
    expect(t.getByText('0,72')).toBeInTheDocument() // dsr from OverfitStatsCard
  })

  it('done result renders exit_model/execution_mode/validation_status provenance (A1, judgment-day round 2)', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': { job_id: 'rob_1', status: 'running' },
      '/api/robustness/status/rob_1': { job_id: 'rob_1', status: 'done', returncode: 0 },
      '/api/robustness/result/rob_1': _resultPayload(),
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Run'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText(/native_bracket/)).toBeInTheDocument()
    expect(t.getByText(/nautilus_trade_fill/)).toBeInTheDocument()
    expect(t.getByText(/VALIDATED/)).toBeInTheDocument()
  })

  it('running -> error renders error banner and stops polling', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': { job_id: 'rob_1', status: 'running' },
      '/api/robustness/status/rob_1': {
        job_id: 'rob_1',
        status: 'error',
        returncode: 1,
        error: 'Exit code 1. Last log:\nboom',
      },
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Run'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText(/Exit code 1/)).toBeInTheDocument()
    expect(clearIntervalSpy).toHaveBeenCalled()
  })

  it('status 404 renders "job expired, relaunch" message and stops polling', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': { job_id: 'rob_1', status: 'running' },
      '/api/robustness/status/rob_1': { ok: false, status: 404, body: { detail: "Job 'rob_1' not found" } },
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Run'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText(/backend may have restarted/)).toBeInTheDocument()
    expect(clearIntervalSpy).toHaveBeenCalled()
  })

  it('422 response from /run renders detail as inline form error', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': {
        ok: false,
        status: 422,
        body: { detail: 'n_trials required' },
      },
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Run'))

    expect(await t.findByText('n_trials required')).toBeInTheDocument()
  })

  it('422 response with the real FastAPI array-shaped detail renders a readable string, no crash', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': {
        ok: false,
        status: 422,
        body: {
          detail: [
            { loc: ['body', 'n_trials'], msg: 'field required', type: 'value_error.missing' },
          ],
        },
      },
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Run'))

    expect(await t.findByText('field required')).toBeInTheDocument()
  })

  it('poll HTTP 500 re-enables the form (Run button + inputs) and shows a re-runnable error', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': { job_id: 'rob_1', status: 'running' },
      '/api/robustness/status/rob_1': { ok: false, status: 500, body: {} },
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Run'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText(/Please re-run/i)).toBeInTheDocument()
    expect(clearIntervalSpy).toHaveBeenCalled()
    expect(t.getByText('Run')).not.toBeDisabled()
    expect(t.getByPlaceholderText(/results\/momentum_long/)).not.toBeDisabled()
  })

  it('poll network error (fetch rejects) re-enables the form and shows a re-runnable error', async () => {
    const user = userEvent.setup()
    global.fetch = vi.fn(async (url) => {
      const path = typeof url === 'string' ? url : url.toString()
      if (path.includes('/api/robustness/run')) {
        return { ok: true, status: 200, json: async () => ({ job_id: 'rob_1', status: 'running' }) }
      }
      if (path.includes('/api/robustness/status/rob_1')) {
        throw new TypeError('Failed to fetch')
      }
      throw new Error(`No mock for ${path}`)
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Run'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText(/backend may have restarted/i)).toBeInTheDocument()
    expect(clearIntervalSpy).toHaveBeenCalled()
    expect(t.getByText('Run')).not.toBeDisabled()
    expect(t.getByPlaceholderText(/results\/momentum_long/)).not.toBeDisabled()
  })

  it('unmount while polling clears the interval', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': { job_id: 'rob_1', status: 'running' },
    })

    const { unmount } = render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Run'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())

    unmount()
    expect(clearIntervalSpy).toHaveBeenCalledWith(999)
  })
})

describe('RobustnessPanel — tab switch', () => {
  it('defaults to the Familia A tab (unchanged behavior — regression)', () => {
    render(<RobustnessPanel />)
    expect(familiaA().getByPlaceholderText(/results\/momentum_long/)).toBeInTheDocument()
  })

  it('switching to the WFO tab hides (not unmounts) the Familia A form and shows the WFO form', async () => {
    const user = userEvent.setup()
    render(<RobustnessPanel />)
    await user.click(screen.getByText('WFO'))

    // A6 (judgment-day): tabs stay mounted (hidden via CSS), never unmounted —
    // so the Familia A form is still in the DOM, just not visible.
    const familiaAContainer = screen.getByTestId('tab-panel-familiaA')
    expect(familiaA().getByPlaceholderText(/results\/momentum_long/)).toBeInTheDocument()
    expect(familiaAContainer).toHaveStyle({ display: 'none' })
    expect(screen.getByTestId('tab-panel-wfo')).toHaveStyle({ display: 'block' })
    const t = wfoPanel()
    expect(t.getByPlaceholderText('momentum_long')).toBeInTheDocument()
    expect(t.getByPlaceholderText('2026-01-01')).toBeInTheDocument()
  })

  it('switching to the Scenarios tab mounts the scenarios launch form', async () => {
    const user = userEvent.setup()
    render(<RobustnessPanel />)
    await user.click(screen.getByText('Scenarios'))

    const t = scenariosPanel()
    expect(t.getByPlaceholderText('momentum_long')).toBeInTheDocument()
    expect(t.getByText('Fees %:')).toBeInTheDocument()
  })

  it('switching back to Familia A restores its (fresh) launch form, no crash', async () => {
    const user = userEvent.setup()
    render(<RobustnessPanel />)
    await user.click(screen.getByText('WFO'))
    await user.click(screen.getByText('Familia A'))

    expect(familiaA().getByPlaceholderText(/results\/momentum_long/)).toBeInTheDocument()
  })

  it('switching tabs away and back preserves a launched WFO job (A6, judgment-day)', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/wfo/run': { job_id: 'wfo_persist', status: 'running' },
    })

    render(<RobustnessPanel />)
    await user.click(screen.getByText('WFO'))
    const t = wfoPanel()
    await user.type(t.getByPlaceholderText('momentum_long'), 'momentum_long')
    await user.type(t.getByPlaceholderText('2026-01-01'), '2026-01-01')
    await user.type(t.getByPlaceholderText('2026-06-30'), '2026-06-30')
    await user.click(t.getByText('Run'))

    await waitFor(() => {
      expect(t.getByText(/job_id: wfo_persist/)).toBeInTheDocument()
    })

    // Switch away to another tab (unmounting the OLD conditional-render
    // implementation would have dropped the running job) and back.
    await user.click(screen.getByText('Scenarios'))
    await user.click(screen.getByText('WFO'))

    expect(wfoPanel().getByText(/job_id: wfo_persist/)).toBeInTheDocument()
    expect(wfoPanel().getByText(/RUNNING/)).toBeInTheDocument()
  })

  it('WFO tab: submitting without strategy shows inline validation error, does NOT POST /wfo/run', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/wfo/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'wfo_1', status: 'running' }
      },
    })

    render(<RobustnessPanel />)
    await user.click(screen.getByText('WFO'))
    const t = wfoPanel()
    await user.type(t.getByPlaceholderText('2026-01-01'), '2026-01-01')
    await user.type(t.getByPlaceholderText('2026-06-30'), '2026-06-30')
    await user.click(t.getByText('Run'))

    expect(t.getByText(/strategy is required/)).toBeInTheDocument()
    expect(runCalls).toHaveLength(0)
  })

  it('WFO tab: optimize checkbox includes optimize:true + n_trials in the POST body', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/wfo/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'wfo_opt', status: 'running' }
      },
    })

    render(<RobustnessPanel />)
    await user.click(screen.getByText('WFO'))
    const t = wfoPanel()
    await user.type(t.getByPlaceholderText('momentum_long'), 'momentum_long')
    await user.type(t.getByPlaceholderText('2026-01-01'), '2026-01-01')
    await user.type(t.getByPlaceholderText('2026-06-30'), '2026-06-30')
    // N trials field shares placeholder "optional" with several other
    // fields (K folds, IS/OOS days, capital, leverage...) — locate it via
    // its label association instead of the placeholder.
    const nTrialsInput = t.getByText('N trials:').parentElement.querySelector('input')
    await user.type(nTrialsInput, '30')
    await user.click(t.getByText(/Optimize \(Optuna TPE\)/))
    await user.click(t.getByText('Run'))

    await waitFor(() => {
      expect(runCalls).toHaveLength(1)
      expect(runCalls[0]).toMatchObject({
        strategy: 'momentum_long',
        from: '2026-01-01',
        to: '2026-06-30',
        n_trials: 30,
        optimize: true,
      })
    })
  })

  it('WFO tab: unchecked optimize does NOT send optimize in the POST body', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/wfo/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'wfo_fixed', status: 'running' }
      },
    })

    render(<RobustnessPanel />)
    await user.click(screen.getByText('WFO'))
    const t = wfoPanel()
    await user.type(t.getByPlaceholderText('momentum_long'), 'momentum_long')
    await user.type(t.getByPlaceholderText('2026-01-01'), '2026-01-01')
    await user.type(t.getByPlaceholderText('2026-06-30'), '2026-06-30')
    await user.click(t.getByText('Run'))

    await waitFor(() => {
      expect(runCalls).toHaveLength(1)
      expect(runCalls[0].optimize).toBeUndefined()
    })
  })

  it('WFO tab: full run lifecycle POSTs /wfo/run, polls status, fetches result, renders WfoFoldsTable + SensitivityHeatmap', async () => {
    const user = userEvent.setup()
    const wfoResult = {
      schema_version: 'familia_b_wfo/4',
      folds: [
        {
          fold_id: 1,
          is_metrics: { total_pnl_pct: 5, sharpe_ratio: 1.1, win_rate: 55, max_drawdown_pct: -5 },
          oos_metrics: { total_pnl_pct: 2, sharpe_ratio: 0.5, win_rate: 48, max_drawdown_pct: -8 },
          decay_pct: -0.6,
          is_window: ['2026-01-01', '2026-02-01'],
          oos_window: ['2026-02-02', '2026-02-16'],
          params: { threshold: 0.5 },
          candidate_params: [{ threshold: 0.5 }],
          overfit_stats: { dsr: 0.5 },
        },
      ],
      oos_profitable_count: 1,
      median_decay_pct: -0.6,
      verdict: 'WARNING',
      dsr: 0.5,
      dsr_incomplete: false,
      decay_incomplete: false,
    }
    global.fetch = _mockFetch({
      '/api/robustness/wfo/run': { job_id: 'wfo_1', status: 'running' },
      '/api/robustness/wfo/status/wfo_1': { job_id: 'wfo_1', status: 'done', returncode: 0 },
      '/api/robustness/wfo/result/wfo_1': wfoResult,
    })

    render(<RobustnessPanel />)
    await user.click(screen.getByText('WFO'))
    const t = wfoPanel()
    await user.type(t.getByPlaceholderText('momentum_long'), 'momentum_long')
    await user.type(t.getByPlaceholderText('2026-01-01'), '2026-01-01')
    await user.type(t.getByPlaceholderText('2026-06-30'), '2026-06-30')
    await user.click(t.getByText('Run'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText('WARNING')).toBeInTheDocument()
  })

  it('Scenarios tab: full run lifecycle POSTs /scenarios/run, polls status, fetches result, renders ScenarioStressTable', async () => {
    const user = userEvent.setup()
    const scenarioResult = {
      schema_version: 'scenarios/2',
      scenarios: [
        {
          name: 'high_fees',
          fees_multiplier: 2,
          slippage_multiplier: 1,
          retention_pct: 0.9,
          degradation_pct: -0.1,
          sign_flipped: false,
          passed: true,
        },
      ],
      passed_count: 1,
      failed_count: 0,
      promotion_gate: 'ROBUST',
      inconclusive: false,
    }
    global.fetch = _mockFetch({
      '/api/robustness/scenarios/run': { job_id: 'scen_1', status: 'running' },
      '/api/robustness/scenarios/status/scen_1': { job_id: 'scen_1', status: 'done', returncode: 0 },
      '/api/robustness/scenarios/result/scen_1': scenarioResult,
    })

    render(<RobustnessPanel />)
    await user.click(screen.getByText('Scenarios'))
    const t = scenariosPanel()
    await user.type(t.getByPlaceholderText('momentum_long'), 'momentum_long')
    await user.type(t.getByPlaceholderText('2026-01-01'), '2026-01-01')
    await user.type(t.getByPlaceholderText('2026-06-30'), '2026-06-30')
    await user.click(t.getByText('Run'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText('ROBUST')).toBeInTheDocument()
    expect(t.getByText('high_fees')).toBeInTheDocument()
  })
})

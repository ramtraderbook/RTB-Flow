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
 * tab switch. That means plain `screen.getByText('Ejecutar')` etc. are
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
    await user.type(t.getByPlaceholderText('obligatorio'), nTrials)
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
    await user.type(t.getByPlaceholderText('obligatorio'), '50')
    await user.click(t.getByText('Ejecutar'))

    expect(t.getByText(/source_dir es obligatorio/)).toBeInTheDocument()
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
    await user.click(t.getByText('Ejecutar'))

    expect(t.getByText(/n_trials debe ser >= 2/)).toBeInTheDocument()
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
    await user.click(t.getByText('Ejecutar'))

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
    await user.click(t.getByText('Ejecutar'))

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
    await user.click(t.getByText('Ejecutar'))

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
    await user.click(t.getByText('Ejecutar'))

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
    await user.click(t.getByText('Ejecutar'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText(/pudo haberse reiniciado/)).toBeInTheDocument()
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
    await user.click(t.getByText('Ejecutar'))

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
    await user.click(t.getByText('Ejecutar'))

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
    await user.click(t.getByText('Ejecutar'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText(/volver a ejecutar/i)).toBeInTheDocument()
    expect(clearIntervalSpy).toHaveBeenCalled()
    expect(t.getByText('Ejecutar')).not.toBeDisabled()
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
    await user.click(t.getByText('Ejecutar'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText(/pudo haberse reiniciado/i)).toBeInTheDocument()
    expect(clearIntervalSpy).toHaveBeenCalled()
    expect(t.getByText('Ejecutar')).not.toBeDisabled()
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
    await user.click(t.getByText('Ejecutar'))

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
    await user.click(screen.getByText('Escenarios'))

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
    await user.click(t.getByText('Ejecutar'))

    await waitFor(() => {
      expect(t.getByText(/job_id: wfo_persist/)).toBeInTheDocument()
    })

    // Switch away to another tab (unmounting the OLD conditional-render
    // implementation would have dropped the running job) and back.
    await user.click(screen.getByText('Escenarios'))
    await user.click(screen.getByText('WFO'))

    expect(wfoPanel().getByText(/job_id: wfo_persist/)).toBeInTheDocument()
    expect(wfoPanel().getByText(/EN CURSO/)).toBeInTheDocument()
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
    await user.click(t.getByText('Ejecutar'))

    expect(t.getByText(/strategy es obligatorio/)).toBeInTheDocument()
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
    await user.click(t.getByText(/Optimizar \(Optuna TPE\)/))
    await user.click(t.getByText('Ejecutar'))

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
    await user.click(t.getByText('Ejecutar'))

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
    await user.click(t.getByText('Ejecutar'))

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
    await user.click(screen.getByText('Escenarios'))
    const t = scenariosPanel()
    await user.type(t.getByPlaceholderText('momentum_long'), 'momentum_long')
    await user.type(t.getByPlaceholderText('2026-01-01'), '2026-01-01')
    await user.type(t.getByPlaceholderText('2026-06-30'), '2026-06-30')
    await user.click(t.getByText('Ejecutar'))

    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText('ROBUST')).toBeInTheDocument()
    expect(t.getByText('high_fees')).toBeInTheDocument()
  })
})

// ── This reform: granular Familia A selection, reattach, cancel, history,
//    new WFO/Scenario fields, validation, error normalization. ─────────────

describe('RobustnessPanel — Familia A granular analysis selection', () => {
  it('all five analyses selected (default) omits `analyses` from the body (backward-compat)', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'rob_all', status: 'running' }
      },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Ejecutar'))

    await waitFor(() => expect(runCalls).toHaveLength(1))
    expect(runCalls[0].analyses).toBeUndefined()
    expect(runCalls[0].n_trials).toBe(50)
  })

  it('unchecking DSR drops the n_trials requirement and sends an `analyses` subset without dsr', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'rob_sub', status: 'running' }
      },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    const t = familiaA()
    await user.type(t.getByPlaceholderText(/results\/momentum_long/), 'results/momentum_long')
    await user.click(t.getByLabelText('DSR')) // uncheck DSR
    await user.click(t.getByText('Ejecutar'))

    await waitFor(() => expect(runCalls).toHaveLength(1))
    expect(runCalls[0].analyses).toEqual(['bootstrap', 'montecarlo', 'pbo', 'whatif'])
    expect(runCalls[0].n_trials).toBeUndefined()
  })

  it('DSR selected but n_trials blank → inline error, does NOT POST', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'rob_x', status: 'running' }
      },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    const t = familiaA()
    await user.type(t.getByPlaceholderText(/results\/momentum_long/), 'results/momentum_long')
    await user.click(t.getByText('Ejecutar'))

    expect(t.getByText(/n_trials es obligatorio cuando se selecciona DSR/)).toBeInTheDocument()
    expect(runCalls).toHaveLength(0)
  })

  it('renders "not selected" placeholders for null blocks (analyses_run subset), no verdict badge', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': { job_id: 'rob_1', status: 'running' },
      '/api/robustness/status/rob_1': { job_id: 'rob_1', status: 'done', returncode: 0 },
      '/api/robustness/result/rob_1': {
        schema_version: 'familia_a/6',
        analyses_run: ['bootstrap'],
        run: {},
        bootstrap: {},
        montecarlo: null,
        overfit_stats: null,
        whatif: null,
      },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Ejecutar'))
    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText(/sobreajuste.*no seleccionado/i)).toBeInTheDocument()
    expect(t.getByText(/Monte Carlo — no seleccionado/i)).toBeInTheDocument()
    expect(t.getByText(/What-if — no seleccionado/i)).toBeInTheDocument()
    expect(t.queryByText('ROBUST')).not.toBeInTheDocument()
    // FIX 3 (judgment-day): bootstrap WAS selected (analyses_run includes
    // it) — its card must render, not a "not selected" placeholder.
    expect(t.getByText('Bootstrap CI', { selector: 'div' })).toBeInTheDocument()
    expect(t.queryByText(/Bootstrap CI — no seleccionado/i)).not.toBeInTheDocument()
  })

  it('bootstrap NOT selected (analyses_run subset omits it) renders the neutral "not selected" placeholder', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': { job_id: 'rob_2', status: 'running' },
      '/api/robustness/status/rob_2': { job_id: 'rob_2', status: 'done', returncode: 0 },
      '/api/robustness/result/rob_2': {
        schema_version: 'familia_a/6',
        analyses_run: ['montecarlo'],
        run: {},
        bootstrap: null,
        montecarlo: { n_permutations: 100 },
        overfit_stats: null,
        whatif: null,
      },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Ejecutar'))
    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText(/Bootstrap CI — no seleccionado/i)).toBeInTheDocument()
  })
})

describe('RobustnessPanel — reattach after reload (localStorage)', () => {
  it('reattaches to a persisted running job on mount and resumes polling', async () => {
    localStorage.setItem(
      'rtb.robustness.familiaA.jobId',
      JSON.stringify({ jobId: 'rob_re', startedAt: Date.now() }),
    )
    global.fetch = _mockFetch({
      '/api/robustness/status/rob_re': { job_id: 'rob_re', status: 'running' },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    const t = familiaA()
    expect(await t.findByText(/job_id: rob_re/)).toBeInTheDocument()
    expect(t.getByText('EN CURSO')).toBeInTheDocument()
    // Poll resumed (setInterval captured).
    await waitFor(() => expect(intervalCallback).not.toBeNull())
  })

  it('reattaches to a persisted DONE job and loads its result', async () => {
    localStorage.setItem(
      'rtb.robustness.familiaA.jobId',
      JSON.stringify({ jobId: 'rob_done', startedAt: Date.now() }),
    )
    global.fetch = _mockFetch({
      '/api/robustness/status/rob_done': { job_id: 'rob_done', status: 'done', returncode: 0 },
      '/api/robustness/result/rob_done': _resultPayload(),
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    const t = familiaA()
    expect(await t.findByText('ROBUST')).toBeInTheDocument()
  })

  it('persisted job now 404 (backend restarted) clears storage and shows a lost-job notice', async () => {
    localStorage.setItem(
      'rtb.robustness.familiaA.jobId',
      JSON.stringify({ jobId: 'rob_gone', startedAt: Date.now() }),
    )
    global.fetch = _mockFetch({
      '/api/robustness/status/rob_gone': { ok: false, status: 404, body: { detail: 'not found' } },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    const t = familiaA()
    expect(await t.findByText(/Se perdió un job anterior/i)).toBeInTheDocument()
    expect(localStorage.getItem('rtb.robustness.familiaA.jobId')).toBeNull()
  })
})

describe('RobustnessPanel — cancel + history', () => {
  it('cancel button terminates a running job and reflects the CANCELLED state', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const cancelCalls = []
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': { job_id: 'rob_c', status: 'running' },
      '/api/robustness/cancel/rob_c': (path, init) => {
        cancelCalls.push(init?.method)
        return { job_id: 'rob_c', status: 'cancelled' }
      },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Ejecutar'))
    await waitFor(() => expect(t.getByText(/job_id: rob_c/)).toBeInTheDocument())

    await user.click(t.getByText('Cancelar'))

    expect(await t.findByText('CANCELADO')).toBeInTheDocument()
    expect(cancelCalls).toEqual(['POST'])
  })

  it('run history lists jobs from GET /jobs, most-recent-first, with a done job Load button', async () => {
    global.fetch = _mockFetch({
      '/api/robustness/jobs': [
        { job_id: 'rob_hist_done', status: 'done', created_at: '2026-07-08T10:00:00Z', source_dir: 'results/aaa' },
        { job_id: 'rob_hist_err', status: 'error', created_at: '2026-07-08T09:00:00Z', source_dir: 'results/bbb' },
      ],
      '/api/robustness/result/rob_hist_done': _resultPayload(),
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    const t = familiaA()
    expect(await t.findByText('results/aaa')).toBeInTheDocument()
    expect(t.getByText('results/bbb')).toBeInTheDocument()

    const user = userEvent.setup()
    await user.click(t.getByText('Cargar'))
    expect(await t.findByText('ROBUST')).toBeInTheDocument()
  })

  it('a slow historical load does NOT clobber a newly launched job (judgment-day R2 FIX B)', async () => {
    const user = userEvent.setup()
    let resolveHistoricalResult
    const historicalResultPending = new Promise((resolve) => {
      resolveHistoricalResult = resolve
    })

    global.fetch = vi.fn(async (url, _init) => {
      const path = typeof url === 'string' ? url : url.toString()
      if (path.includes('/api/robustness/jobs')) {
        return {
          ok: true,
          status: 200,
          json: async () => [
            { job_id: 'rob_hist_done', status: 'done', created_at: '2026-07-08T10:00:00Z', source_dir: 'results/aaa' },
          ],
        }
      }
      if (path.includes('/api/robustness/result/rob_hist_done')) {
        // Never resolves until the test manually releases it — simulates the
        // historical /result fetch still in flight when the user launches a
        // fresh job.
        await historicalResultPending
        return { ok: true, status: 200, json: async () => _resultPayload() }
      }
      if (path.includes('/api/robustness/run')) {
        return { ok: true, status: 200, json: async () => ({ job_id: 'rob_new', status: 'running' }) }
      }
      if (path.includes('/api/robustness/status/rob_new')) {
        return { ok: true, status: 200, json: async () => ({ job_id: 'rob_new', status: 'running' }) }
      }
      if (path.includes('/jobs')) {
        return { ok: true, status: 200, json: async () => [] }
      }
      throw new Error(`No mock for ${path}`)
    })

    render(<RobustnessPanel />)
    const t = familiaA()
    expect(await t.findByText('results/aaa')).toBeInTheDocument()

    // Kick off the historical load — its /result fetch hangs.
    await user.click(t.getByText('Cargar'))

    // Before it resolves, launch a fresh job.
    await fillForm(user)
    await user.click(t.getByText('Ejecutar'))
    await waitFor(() => expect(t.getByText(/job_id: rob_new/)).toBeInTheDocument())
    expect(t.getByText('EN CURSO')).toBeInTheDocument()

    // Now release the stale historical /result fetch.
    await act(async () => {
      resolveHistoricalResult()
      await historicalResultPending
    })

    // The new job's running state must be untouched — the historical result
    // must NOT have landed on top of it.
    expect(t.getByText(/job_id: rob_new/)).toBeInTheDocument()
    expect(t.getByText('EN CURSO')).toBeInTheDocument()
    expect(t.queryByText('ROBUST')).not.toBeInTheDocument()
  })
})

describe('RobustnessPanel — fetchResult error normalization + polling guard', () => {
  it('a done job whose /result returns a FastAPI array detail renders a readable string (not [object Object])', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/robustness/run': { job_id: 'rob_1', status: 'running' },
      '/api/robustness/status/rob_1': { job_id: 'rob_1', status: 'done', returncode: 0 },
      '/api/robustness/result/rob_1': {
        ok: false,
        status: 500,
        body: { detail: [{ loc: ['x'], msg: 'boom detail', type: 'x' }] },
      },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Ejecutar'))
    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })

    expect(await t.findByText(/boom detail/)).toBeInTheDocument()
    expect(t.queryByText(/\[object Object\]/)).not.toBeInTheDocument()
  })

  it('a stale poll resolving `running` after the job is done does NOT resurrect the running state', async () => {
    const user = userEvent.setup()
    let statusReturn = { job_id: 'rob_1', status: 'done', returncode: 0 }
    global.fetch = _mockFetch({
      '/api/robustness/run': { job_id: 'rob_1', status: 'running' },
      '/api/robustness/status/rob_1': () => statusReturn,
      '/api/robustness/result/rob_1': _resultPayload(),
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()
    await user.click(t.getByText('Ejecutar'))
    await waitFor(() => expect(intervalCallback).not.toBeNull())
    await act(async () => {
      await intervalCallback()
    })
    expect(await t.findByText('ROBUST')).toBeInTheDocument()

    // A late/stale poll now reports running again — the settled latch must
    // ignore it (no regression to a RUNNING panel).
    statusReturn = { job_id: 'rob_1', status: 'running' }
    await act(async () => {
      await intervalCallback()
    })
    expect(t.getByText('ROBUST')).toBeInTheDocument()
    expect(t.queryByText('EN CURSO')).not.toBeInTheDocument()
  })

  it('a stale in-flight poll from a CANCELLED job A resolving after job B is launched does NOT clobber B (cross-job race, judgment-day FIX 1)', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const user = userEvent.setup()
    let runCallCount = 0
    let resolveStatusA
    const statusAPending = new Promise((resolve) => {
      resolveStatusA = resolve
    })

    global.fetch = vi.fn(async (url, _init) => {
      const path = typeof url === 'string' ? url : url.toString()
      if (path.includes('/api/robustness/run')) {
        runCallCount += 1
        const jobId = runCallCount === 1 ? 'rob_a' : 'rob_b'
        return { ok: true, status: 200, json: async () => ({ job_id: jobId, status: 'running' }) }
      }
      if (path.includes('/api/robustness/cancel/rob_a')) {
        return { ok: true, status: 200, json: async () => ({ job_id: 'rob_a', status: 'cancelled' }) }
      }
      if (path.includes('/api/robustness/status/rob_a')) {
        // Never resolves until the test manually releases it — simulates a
        // poll still in flight when the user cancels A and launches B.
        await statusAPending
        return { ok: true, status: 200, json: async () => ({ job_id: 'rob_a', status: 'done', returncode: 0 }) }
      }
      if (path.includes('/api/robustness/status/rob_b')) {
        return { ok: true, status: 200, json: async () => ({ job_id: 'rob_b', status: 'running' }) }
      }
      if (path.includes('/api/robustness/result/rob_a')) {
        return { ok: true, status: 200, json: async () => _resultPayload() }
      }
      if (path.includes('/jobs')) {
        return { ok: true, status: 200, json: async () => [] }
      }
      throw new Error(`No mock for ${path}`)
    })

    render(<RobustnessPanel />)
    await fillForm(user)
    const t = familiaA()

    // Launch job A.
    await user.click(t.getByText('Ejecutar'))
    await waitFor(() => expect(t.getByText(/job_id: rob_a/)).toBeInTheDocument())
    await waitFor(() => expect(intervalCallback).not.toBeNull())
    const pollA = intervalCallback

    // Kick off A's poll — its /status fetch hangs on statusAPending.
    act(() => {
      pollA()
    })

    // Cancel A while its poll is still in flight, then launch a fresh job B.
    await user.click(t.getByText('Cancelar'))
    await waitFor(() => expect(t.getByText('CANCELADO')).toBeInTheDocument())

    await user.click(t.getByText('Ejecutar'))
    await waitFor(() => expect(t.getByText(/job_id: rob_b/)).toBeInTheDocument())
    expect(t.getByText('EN CURSO')).toBeInTheDocument()
    expect(JSON.parse(localStorage.getItem('rtb.robustness.familiaA.jobId')).jobId).toBe('rob_b')

    // Now release A's stale in-flight poll — it resolves 'done' (terminal)
    // for a job that is no longer active.
    await act(async () => {
      resolveStatusA()
      await statusAPending
    })

    // B's state must be untouched: still running, still in localStorage, and
    // NOT overwritten with A's stale 'done' payload/result.
    expect(t.getByText(/job_id: rob_b/)).toBeInTheDocument()
    expect(t.getByText('EN CURSO')).toBeInTheDocument()
    expect(t.queryByText('COMPLETADO')).not.toBeInTheDocument()
    expect(JSON.parse(localStorage.getItem('rtb.robustness.familiaA.jobId')).jobId).toBe('rob_b')

    // B's own polling must still be alive — firing its interval should still
    // reflect B's (mocked) running status, not have been silently stopped.
    await act(async () => {
      await intervalCallback()
    })
    expect(t.getByText('EN CURSO')).toBeInTheDocument()
  })
})

describe('RobustnessPanel — new WFO/Scenario config fields + validation', () => {
  it('WFO sends slippage_pct/fees_pct and (with optimize) fitness_metric/min_trades', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/wfo/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'wfo_cfg', status: 'running' }
      },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    await user.click(screen.getByText('WFO'))
    const t = wfoPanel()
    await user.type(t.getByPlaceholderText('momentum_long'), 'momentum_long')
    await user.type(t.getByPlaceholderText('2026-01-01'), '2026-01-01')
    await user.type(t.getByPlaceholderText('2026-06-30'), '2026-06-30')
    await user.type(t.getByLabelText('Slippage %:'), '0.02')
    await user.type(t.getByLabelText('Fees %:'), '0.055')
    await user.click(t.getByText(/Optimizar \(Optuna TPE\)/))
    await user.selectOptions(t.getByLabelText('Métrica de fitness:'), 'profit_factor')
    await user.type(t.getByLabelText('Min trades:'), '8')
    await user.click(t.getByText('Ejecutar'))

    await waitFor(() => expect(runCalls).toHaveLength(1))
    expect(runCalls[0]).toMatchObject({
      slippage_pct: 0.02,
      fees_pct: 0.055,
      optimize: true,
      fitness_metric: 'profit_factor',
      min_trades: 8,
    })
  })

  it('WFO leverage typed as a float is rejected client-side (integer-only), no POST', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/wfo/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'wfo_lev', status: 'running' }
      },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    await user.click(screen.getByText('WFO'))
    const t = wfoPanel()
    await user.type(t.getByPlaceholderText('momentum_long'), 'momentum_long')
    await user.type(t.getByPlaceholderText('2026-01-01'), '2026-01-01')
    await user.type(t.getByPlaceholderText('2026-06-30'), '2026-06-30')
    await user.type(t.getByLabelText('Leverage:'), '1.5')
    await user.click(t.getByText('Ejecutar'))

    expect(t.getByText(/leverage debe ser un número entero/)).toBeInTheDocument()
    expect(runCalls).toHaveLength(0)
  })

  it('WFO reversed date range (from > to) is rejected, no POST', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/wfo/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'wfo_d', status: 'running' }
      },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    await user.click(screen.getByText('WFO'))
    const t = wfoPanel()
    await user.type(t.getByPlaceholderText('momentum_long'), 'momentum_long')
    await user.type(t.getByPlaceholderText('2026-01-01'), '2026-06-30')
    await user.type(t.getByPlaceholderText('2026-06-30'), '2026-01-01')
    await user.click(t.getByText('Ejecutar'))

    expect(t.getByText(/from debe ser anterior o igual a to/)).toBeInTheDocument()
    expect(runCalls).toHaveLength(0)
  })

  it('Scenarios sends fee_multiplier and slippage_multiplier in the body', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/scenarios/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'scen_m', status: 'running' }
      },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    await user.click(screen.getByText('Escenarios'))
    const t = scenariosPanel()
    await user.type(t.getByPlaceholderText('momentum_long'), 'momentum_long')
    await user.type(t.getByPlaceholderText('2026-01-01'), '2026-01-01')
    await user.type(t.getByPlaceholderText('2026-06-30'), '2026-06-30')
    await user.type(t.getByLabelText('Multiplicador fee:'), '3')
    await user.type(t.getByLabelText('Multiplicador slippage:'), '4')
    await user.click(t.getByText('Ejecutar'))

    await waitFor(() => expect(runCalls).toHaveLength(1))
    expect(runCalls[0]).toMatchObject({ fee_multiplier: 3, slippage_multiplier: 4 })
  })

  it('Scenarios negative capital is rejected client-side, no POST', async () => {
    const user = userEvent.setup()
    const runCalls = []
    global.fetch = _mockFetch({
      '/api/robustness/scenarios/run': (path, init) => {
        runCalls.push(JSON.parse(init.body))
        return { job_id: 'scen_c', status: 'running' }
      },
      '/jobs': [],
    })

    render(<RobustnessPanel />)
    await user.click(screen.getByText('Escenarios'))
    const t = scenariosPanel()
    await user.type(t.getByPlaceholderText('momentum_long'), 'momentum_long')
    await user.type(t.getByPlaceholderText('2026-01-01'), '2026-01-01')
    await user.type(t.getByPlaceholderText('2026-06-30'), '2026-06-30')
    await user.type(t.getByLabelText('Capital:'), '-5')
    await user.click(t.getByText('Ejecutar'))

    expect(t.getByText(/capital debe ser > 0/)).toBeInTheDocument()
    expect(runCalls).toHaveLength(0)
  })
})

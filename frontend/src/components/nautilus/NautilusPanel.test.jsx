/**
 * Tests for NautilusPanel (backtest panel).
 *
 * Coverage:
 * - Idle state: strategies populated, RUN BACKTEST button enabled
 * - After run → done flow: TRADES section, CSV/JSON export buttons, BY EXIT REASON
 *   and BY MARKET MODE breakdown sections appear
 * - 0 trades result: TRADES (0) section shown with an explicit empty-state message
 *
 * Mocks:
 * - @tanstack/react-virtual → useVirtualizer stub (needed by TradesDetailTable)
 * - global.fetch → URL dispatcher covering strategies / runs / run / status / result
 * - URL.createObjectURL / revokeObjectURL → stubs for downloadBlob
 * - setInterval spy → captures polling callback so we can fire it manually.
 *   This avoids using vi.useFakeTimers() which would break waitFor/findByText.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, fireEvent, waitFor } from '@testing-library/react'
import NautilusPanel from './NautilusPanel'

// ── Mock heavy dep from TradesDetailTable (same module, always needed) ─────────

vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: () => ({
    getTotalSize: () => 0,
    getVirtualItems: () => [],
    measureElement: () => {},
  }),
}))

// ── Fixtures ──────────────────────────────────────────────────────────────────

function makeTrade(id, direction, exit_reason) {
  return {
    id,
    direction,
    entry_time: 1700000000000 + id * 1000,
    exit_time: 1700001000000 + id * 1000,
    entry_price: 50000,
    exit_price: 50500,
    exit_reason,
    pnl_gross: 25,
    pnl_net: 22,
    pnl_pct: 0.5,
    duration_seconds: 1000,
    max_favorable: 30,
    max_adverse: -5,
    convergence_score: 3,
    market_mode: 'TRENDING_BULLISH',
    position_size_usdt: 500,
    leverage: 5,
    is_partial: false,
    strategy_name: 'momentum_long',
  }
}

const MOCK_TRADES = [
  makeTrade(1, 'LONG', 'take_profit_1'),
  makeTrade(2, 'SHORT', 'stop_loss'),
  makeTrade(3, 'LONG', 'take_profit_1'),
]

const MOCK_METRICS = {
  total_pnl: 26,
  total_pnl_pct: 2.6,
  win_rate: 66.7,
  profit_factor: 2.3,
  total_trades: 3,
  max_drawdown_pct: 5.0,
  sharpe_ratio: 1.5,
  expectancy: 8.7,
  avg_win: 24.5,
  avg_loss: -23,
  sqn: 1.2,
  calmar_ratio: 1.3,
  by_exit_reason: {
    take_profit_1: { count: 2, win_rate: 100, total_pnl: 49, avg_pnl: 24.5 },
    stop_loss: { count: 1, win_rate: 0, total_pnl: -23, avg_pnl: -23 },
  },
  by_market_mode: {
    TRENDING_BULLISH: { trades: 2, win_rate: 100, total_pnl: 49, avg_pnl: 24.5 },
    RANGING: { trades: 1, win_rate: 0, total_pnl: -23, avg_pnl: -23 },
  },
}

const MOCK_RESULT = {
  run_id: 'run-001',
  strategy: 'momentum_long.yaml',
  date_from: '2026-03-10',
  date_to: '2026-03-10',
  execution_mode: 'nautilus_trade_fill',
  validation_status: 'VALIDATED',
  result_class: 'VALIDATED',
  gate_status: 'passed',
  gate_metadata: {},
  cache_source: null,
  cache_mode: 'none',
  cache_dir: null,
  actor_plan: null,
  cache_stats: null,
  trades: MOCK_TRADES,
  metrics: MOCK_METRICS,
  equity_curve: [1000],
  report_text: 'Backtest complete.',
}

// ── Fetch factory ─────────────────────────────────────────────────────────────

function makeJsonResponse(body, ok = true) {
  return { ok, status: ok ? 200 : 400, json: async () => body }
}

function makeFetch({ trades = MOCK_TRADES, dataRange = { min_date: '2026-01-01', max_date: '2026-06-30', available_days: 181, days: ['2026-03-10'] } } = {}) {
  const result = { ...MOCK_RESULT, trades }
  return vi.fn(async (url, init) => {
    const path = typeof url === 'string' ? url : url.toString()
    const method = (init?.method ?? 'GET').toUpperCase()

    // Most specific patterns first to avoid substring collisions
    if (path.includes('/data-range')) return makeJsonResponse(dataRange)
    if (path.includes('/runs/run-001/result')) return makeJsonResponse(result)
    if (path.includes('/runs/run-001/status')) {
      return makeJsonResponse({
        status: 'done',
        progress_pct: 100,
        strategy: 'momentum_long.yaml',
        date_from: '2026-03-10',
        date_to: '2026-03-10',
      })
    }
    if (path.endsWith('/run') && method === 'POST') {
      return makeJsonResponse({
        run_id: 'run-001',
        status: 'running',
        strategy: 'momentum_long.yaml',
        date_from: '2026-03-10',
        date_to: '2026-03-10',
      })
    }
    if (path.endsWith('/strategies')) return makeJsonResponse({ strategies: ['momentum_long.yaml'] })
    // /runs — rehydration check (empty → no active run)
    if (path.endsWith('/runs')) return makeJsonResponse([])

    return makeJsonResponse({}, false)
  })
}

// ── Setup / teardown ──────────────────────────────────────────────────────────

// Captured reference to the polling callback set by startPolling's setInterval.
// We spy on setInterval so we can fire it manually without faking ALL timers
// (faking all timers breaks waitFor / findByText in @testing-library/react).
let intervalCallback = null

beforeEach(() => {
  intervalCallback = null

  // Intercept setInterval to capture the polling callback.
  vi.spyOn(globalThis, 'setInterval').mockImplementation((fn) => {
    intervalCallback = fn
    return 999  // non-zero truthy ID so clearInterval guard works normally
  })

  global.fetch = makeFetch()
  global.URL.createObjectURL = vi.fn(() => 'blob:mock-url')
  global.URL.revokeObjectURL = vi.fn()
})

afterEach(() => {
  vi.restoreAllMocks()
})

// ── Helper ────────────────────────────────────────────────────────────────────

/**
 * Drives the panel from idle → running → done in one call.
 * Must be called after render() in the calling test.
 */
async function driveRunToDone() {
  // Wait for strategies to populate the dropdown
  await screen.findByText('momentum_long.yaml')

  // Click Run (triggers async handleRun → POST /run → startPolling → setInterval)
  fireEvent.click(screen.getByRole('button', { name: 'CORRER BACKTEST' }))

  // Wait for startPolling to capture the interval callback
  await waitFor(() => {
    expect(intervalCallback).not.toBeNull()
  })

  // Fire the polling callback manually (simulates the 2s interval tick).
  // The callback: fetch /status → done → fetch /result → setResult(...)
  await act(async () => {
    await intervalCallback()
  })
}

// ── Tests ─────────────────────────────────────────────────────────────────────

describe('NautilusPanel', () => {
  it('renders idle state with strategies dropdown and enabled Run button', async () => {
    render(<NautilusPanel />)
    expect(await screen.findByText('momentum_long.yaml')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'CORRER BACKTEST' })).not.toBeDisabled()
  })

  it('shows TRADES section with trade count after run completes', async () => {
    render(<NautilusPanel />)
    await driveRunToDone()
    expect(screen.getByText('TRADES (3)')).toBeInTheDocument()
  })

  it('shows CSV Trades export button after run completes', async () => {
    render(<NautilusPanel />)
    await driveRunToDone()
    expect(screen.getByRole('button', { name: 'CSV de trades' })).toBeInTheDocument()
  })

  it('shows JSON Metrics export button after run completes', async () => {
    render(<NautilusPanel />)
    await driveRunToDone()
    expect(screen.getByRole('button', { name: 'JSON de métricas' })).toBeInTheDocument()
  })

  it('shows BY EXIT REASON breakdown after run completes', async () => {
    render(<NautilusPanel />)
    await driveRunToDone()
    expect(screen.getByText('POR MOTIVO DE SALIDA')).toBeInTheDocument()
  })

  it('shows BY MARKET MODE breakdown after run completes', async () => {
    render(<NautilusPanel />)
    await driveRunToDone()
    expect(screen.getByText('POR MODO DE MERCADO')).toBeInTheDocument()
  })

  it('does not switch away from a live run when a history row is clicked (FIX-3)', async () => {
    const seen = { oldResult: false }
    global.fetch = vi.fn(async (url, init) => {
      const path = typeof url === 'string' ? url : url.toString()
      const method = (init?.method ?? 'GET').toUpperCase()

      if (path.includes('/runs/run-old/result')) {
        seen.oldResult = true
        return makeJsonResponse({ run_id: 'run-old', strategy: 'old_strat', trades: [], metrics: {} })
      }
      if (path.includes('/runs/run-live/status')) {
        return makeJsonResponse({
          status: 'running',
          progress_pct: 10,
          strategy: 'momentum_long.yaml',
          date_from: '2026-03-10',
          date_to: '2026-03-10',
        })
      }
      if (path.endsWith('/run') && method === 'POST') {
        return makeJsonResponse({
          run_id: 'run-live',
          status: 'running',
          strategy: 'momentum_long.yaml',
          date_from: '2026-03-10',
          date_to: '2026-03-10',
        })
      }
      if (path.endsWith('/strategies')) return makeJsonResponse({ strategies: ['momentum_long.yaml'] })
      if (path.endsWith('/runs')) {
        return makeJsonResponse([
          {
            run_id: 'run-old',
            status: 'done',
            strategy: 'old_strat',
            date_from: '2026-03-01',
            date_to: '2026-03-01',
            result_class: 'VALIDATED',
          },
        ])
      }
      return makeJsonResponse({}, false)
    })

    render(<NautilusPanel />)
    await screen.findByText('momentum_long.yaml')
    // The finished run shows in history and is selectable while idle.
    const idleRow = await screen.findByText('old_strat')
    expect(idleRow.closest('button')).not.toBeDisabled()

    // Launch a run — it stays 'running' (poll callback captured, never fired).
    fireEvent.click(screen.getByRole('button', { name: 'CORRER BACKTEST' }))
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'CORRIENDO…' })).toBeDisabled()
    })

    // History rows go inert; clicking one must NOT repoint runId or fetch its result.
    const liveRow = screen.getByText('old_strat').closest('button')
    expect(liveRow).toBeDisabled()
    fireEvent.click(liveRow)

    expect(seen.oldResult).toBe(false)
    // RUN stays disabled — no double-launch, poll target unchanged.
    expect(screen.getByRole('button', { name: 'CORRIENDO…' })).toBeDisabled()
  })

  it('renders TRADES (0) section with an explicit empty-state message when result has 0 trades', async () => {
    global.fetch = makeFetch({ trades: [] })

    render(<NautilusPanel />)
    await driveRunToDone()

    // Section is always shown; with 0 trades it surfaces an empty-state message
    // instead of the table (no silent hide).
    expect(screen.getByText('MÉTRICAS')).toBeInTheDocument()
    expect(screen.getByText('TRADES (0)')).toBeInTheDocument()
    expect(screen.getByText(/no abrió ninguna posición/i)).toBeInTheDocument()
  })

  // RA2-001: a /data-range that reports zero days (empty archive OR the
  // endpoint's fail-soft OSError shape) must not be read as "all covered".
  it('treats a zero-day data-range as coverage-unknown, not full coverage', async () => {
    global.fetch = makeFetch({
      dataRange: { min_date: null, max_date: null, available_days: 0, days: [] },
    })

    render(<NautilusPanel />)

    expect(
      await screen.findByText(/No se pudo verificar la cobertura de datos/i),
    ).toBeInTheDocument()
  })

  it('treats a populated data-range as coverage-known', async () => {
    render(<NautilusPanel />)

    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'CORRER BACKTEST' })).toBeEnabled(),
    )
    expect(screen.queryByText(/No se pudo verificar la cobertura de datos/i)).toBeNull()
  })
})

/**
 * NautilusScreening tests — SDD WU 3.6 Phase 4.
 *
 * Covers:
 * - SCREENING badge renders when result_class === "SCREENING"
 * - SCREENING badge absent when result_class is "LEGACY" or absent
 * - S1: ConfigPanel Nautilus toggle binds use_nautilus:true to run payload
 *
 * Strategy: mock useGeneratorStore, render ResultsTable / ConfigPanel, assert against DOM.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import ResultsTable from './ResultsTable'
import ConfigPanel from './ConfigPanel'

// Module mocks — Vitest hoists these above imports.
vi.mock('../../hooks/useGenerator', () => ({
  useGeneratorStore: vi.fn(),
}))
vi.mock('../../utils/generatorSound', () => ({
  playGeneratorDoneSound: vi.fn(),
  primeGeneratorDoneSound: vi.fn(),
}))

// ── Helpers ───────────────────────────────────────────────────────────────────

function _baseRow(overrides = {}) {
  return {
    id: 1,
    strategy_name: 'test_strategy',
    direction: 'LONG',
    profit_factor: 1.8,
    win_rate: 55,
    max_drawdown_pct: -8,
    total_trades: 42,
    ret_dd_ratio: 1.5,
    stagnation_pct: 18,
    fitness_score: 0.75,
    passes_filters: 1,
    result_class: 'LEGACY',
    ...overrides,
  }
}

function _storeWith(results) {
  return {
    results,
    allResults: [],
    status: 'completed',
    loading: false,
    sortKey: 'fitness_score',
    sortDir: 'desc',
    expandedId: null,
    showAllResults: false,
    runType: 'auto',
    setSort: vi.fn(),
    setExpanded: vi.fn(),
    setShowAllResults: vi.fn(),
    saveStrategy: vi.fn(),
    downloadYaml: vi.fn(),
  }
}

// ── Tests ─────────────────────────────────────────────────────────────────────

describe('SCREENING badge (ResultsTable)', () => {
  beforeEach(async () => {
    vi.clearAllMocks()
    const mod = await import('../../hooks/useGenerator')
    mod.useGeneratorStore.mockReturnValue(_storeWith([]))
  })

  it('renders SCREENING badge when result_class === "SCREENING"', async () => {
    const mod = await import('../../hooks/useGenerator')
    mod.useGeneratorStore.mockReturnValue(
      _storeWith([_baseRow({ result_class: 'SCREENING', strategy_name: 'nautilus_strat' })])
    )
    render(<ResultsTable />)
    expect(screen.getByText('SCREENING')).toBeInTheDocument()
  })

  it('does NOT render SCREENING badge when result_class === "LEGACY"', async () => {
    const mod = await import('../../hooks/useGenerator')
    mod.useGeneratorStore.mockReturnValue(
      _storeWith([_baseRow({ result_class: 'LEGACY', strategy_name: 'legacy_strat' })])
    )
    render(<ResultsTable />)
    expect(screen.queryByText('SCREENING')).not.toBeInTheDocument()
  })

  it('does NOT render SCREENING badge when result_class is absent', async () => {
    const mod = await import('../../hooks/useGenerator')
    const row = _baseRow({ strategy_name: 'no_class_strat' })
    delete row.result_class
    mod.useGeneratorStore.mockReturnValue(_storeWith([row]))
    render(<ResultsTable />)
    expect(screen.queryByText('SCREENING')).not.toBeInTheDocument()
  })
})

// ── S1: ConfigPanel Nautilus toggle → use_nautilus in run payload ─────────────

describe('ConfigPanel Nautilus toggle → use_nautilus in run payload (S1)', () => {
  it('toggle defaults ON; startRun includes use_nautilus:true without any user interaction', async () => {
    vi.clearAllMocks()
    // Stub fetch for any side-effect calls (e.g. data-range endpoint)
    vi.spyOn(globalThis, 'fetch').mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({}),
    })

    const mockStartRun = vi.fn()
    const store = {
      config: {
        combinator: {
          modules: ['orderflow', 'general'],
          backtest_mode: 'precise',
          sizing_mode: 'convergence',
          base_pct: 5.0,
          per_extra_optional: 2.0,
          max_pct: 10.0,
          fixed_usd_amount: 100.0,
          direction: 'LONG',
          timeframes: ['5m', '15m'],
          allowed_market_modes: ['TRENDING_BULLISH', 'RANGE'],
          num_indicators: [2, 3],
          sl_range: [0.3, 0.8],
          sl_step: 0.1,
          tp_type: 'rr_ratio',
          tp1_range: [2.0, 3.5],
          tp2_range: [2.0, 3.5],
          max_hold_range: [1200, 3600],
          trailing_enabled: true,
          trailing_type: 'structure',
          max_strategies: 50,
        },
        date_from: '2026-01-01',
        date_to: '2026-03-01',
        initial_capital: 1000,
        leverage: 5,
        slippage_pct: 0.001,
        taker_fee: 0.0004,
        maker_fee: 0.0002,
        min_profit_factor: 1.5,
        max_drawdown_pct: -20,
        min_trades: 20,
        min_win_rate: 45,
        max_consecutive_losses: 5,
        min_avg_trade_pnl: 0,
        max_stagnation_pct: 50,
        shuffle: false,
        seed: null,
        manual_yaml: '',
        notification_sound_enabled: false,
        llm: { dry_run: false },
      },
      status: 'idle',
      loading: false,
      runType: 'auto',
      setConfig: vi.fn(),
      setCombinator: vi.fn(),
      startRun: mockStartRun,
      runManual: vi.fn(),
      stopRun: vi.fn(),
      pauseRun: vi.fn(),
      resumeRun: vi.fn(),
      startLLMRun: vi.fn(),
    }

    const mod = await import('../../hooks/useGenerator')
    // Handle both plain call and selector form: useGeneratorStore() and useGeneratorStore(s => s.x)
    mod.useGeneratorStore.mockImplementation((selector) => {
      if (typeof selector === 'function') return selector(store)
      return store
    })

    render(<ConfigPanel />)

    // Toggle now starts ON by default (Change 1: Cribado is the default engine)
    expect(screen.getByText('NAUTILUS ENGINE: ON')).toBeInTheDocument()

    // Click the auto run button without toggling anything — Nautilus is already ON
    fireEvent.click(screen.getByText('▶ GENERATE & BACKTEST'))

    // startRun must be called with use_nautilus: true by default
    await waitFor(() => {
      expect(mockStartRun).toHaveBeenCalledWith(
        expect.objectContaining({ use_nautilus: true })
      )
    })

    vi.restoreAllMocks()
  })

  it('toggle OFF sends use_nautilus:false (Legacy path remains accessible)', async () => {
    vi.clearAllMocks()
    vi.spyOn(globalThis, 'fetch').mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({}),
    })

    const mockStartRun = vi.fn()
    const store = {
      config: {
        combinator: {
          modules: ['orderflow', 'general'],
          backtest_mode: 'precise',
          sizing_mode: 'convergence',
          base_pct: 5.0,
          per_extra_optional: 2.0,
          max_pct: 10.0,
          fixed_usd_amount: 100.0,
          direction: 'LONG',
          timeframes: ['5m', '15m'],
          allowed_market_modes: ['TRENDING_BULLISH', 'RANGE'],
          num_indicators: [2, 3],
          sl_range: [0.3, 0.8],
          sl_step: 0.1,
          tp_type: 'rr_ratio',
          tp1_range: [2.0, 3.5],
          tp2_range: [2.0, 3.5],
          max_hold_range: [1200, 3600],
          trailing_enabled: true,
          trailing_type: 'structure',
          max_strategies: 50,
        },
        date_from: '2026-01-01',
        date_to: '2026-03-01',
        initial_capital: 1000,
        leverage: 5,
        slippage_pct: 0.001,
        taker_fee: 0.0004,
        maker_fee: 0.0002,
        min_profit_factor: 1.5,
        max_drawdown_pct: -20,
        min_trades: 20,
        min_win_rate: 45,
        max_consecutive_losses: 5,
        min_avg_trade_pnl: 0,
        max_stagnation_pct: 50,
        shuffle: false,
        seed: null,
        manual_yaml: '',
        notification_sound_enabled: false,
        llm: { dry_run: false },
      },
      status: 'idle',
      loading: false,
      runType: 'auto',
      setConfig: vi.fn(),
      setCombinator: vi.fn(),
      startRun: mockStartRun,
      runManual: vi.fn(),
      stopRun: vi.fn(),
      pauseRun: vi.fn(),
      resumeRun: vi.fn(),
      startLLMRun: vi.fn(),
    }

    const mod = await import('../../hooks/useGenerator')
    mod.useGeneratorStore.mockImplementation((selector) => {
      if (typeof selector === 'function') return selector(store)
      return store
    })

    render(<ConfigPanel />)

    // Toggle starts ON — click to turn OFF (switch to Legacy)
    expect(screen.getByText('NAUTILUS ENGINE: ON')).toBeInTheDocument()
    const toggleRow = screen.getByTestId('nautilus-toggle-row')
    fireEvent.click(toggleRow.firstElementChild.lastElementChild)
    expect(screen.getByText('NAUTILUS ENGINE: OFF')).toBeInTheDocument()

    // Run — should send use_nautilus:false (Legacy path)
    fireEvent.click(screen.getByText('▶ GENERATE & BACKTEST'))
    await waitFor(() => {
      expect(mockStartRun).toHaveBeenCalledWith(
        expect.objectContaining({ use_nautilus: false })
      )
    })

    vi.restoreAllMocks()
  })
})

// ── PR3: Promotion action in ResultsTable (SCREENING → fresh VALIDATED path) ──
// TDD RED: tests written before the button/handler in ResultsTable.jsx
// Covers: button presence only for SCREENING (generator nautilus context), onClick triggers
// fetch to /api/nautilus/backtest/run with cache_mode:"none" + execution_mode for fresh
// (no cache), plus follow-up /strategies/{id}/promote to inject lineage metadata.
// Reuses existing nautilus launch contract (see NautilusPanel handleRun).

describe('PR3 promotion action (ResultsTable SCREENING rows)', () => {
  beforeEach(async () => {
    vi.clearAllMocks()
    const mod = await import('../../hooks/useGenerator')
    mod.useGeneratorStore.mockReturnValue(_storeWith([]))
  })

  it('renders "Validate fresh" button for SCREENING result_class rows (nautilus_native context)', async () => {
    const mod = await import('../../hooks/useGenerator')
    mod.useGeneratorStore.mockReturnValue(
      _storeWith([_baseRow({ result_class: 'SCREENING', strategy_name: 'screening_strat', id: 7 })])
    )
    render(<ResultsTable />)
    // Button text per narrow impl (may be "Validate fresh" or "Validate fresh (promote...)")
    expect(screen.getByText(/Validate fresh/i)).toBeInTheDocument()
  })

  it('does NOT render "Validate fresh" button for non-SCREENING rows', async () => {
    const mod = await import('../../hooks/useGenerator')
    mod.useGeneratorStore.mockReturnValue(
      _storeWith([_baseRow({ result_class: 'LEGACY', strategy_name: 'legacy_strat', id: 8 })])
    )
    render(<ResultsTable />)
    expect(screen.queryByText(/Validate fresh/i)).not.toBeInTheDocument()
  })

  it('on promote click for SCREENING row: launches fresh nautilus (cache_mode none, no cache flags) + records promotion metadata', async () => {
    const mockFetch = vi.fn()
      .mockResolvedValueOnce({ ok: true, json: async () => ({ date_from: '2026-03-10', date_to: '2026-03-12', initial_capital: 1000, leverage: 5 }) }) // run detail
      .mockResolvedValueOnce({ ok: true, json: async () => ({ id: 42, yaml_content: 'name: foo\ndirection: LONG\n...' }) }) // strat detail
      .mockResolvedValueOnce({ ok: true, json: async () => ({ run_id: 'nautilus_val_999', status: 'running' }) }) // nautilus /run fresh
      .mockResolvedValueOnce({ ok: true, json: async () => ({ status: 'done' }) }) // status poll → done (gate requires done before promote)
      .mockResolvedValueOnce({ ok: true, json: async () => ({ status: 'recorded' }) }) // mark promote

    globalThis.fetch = mockFetch

    const mod = await import('../../hooks/useGenerator')
    const fakeLoadRun = vi.fn()
    mod.useGeneratorStore.mockReturnValue({
      ..._storeWith([_baseRow({ result_class: 'SCREENING', strategy_name: 'promo_strat', id: 42 })]),
      selectedRunId: 'gen_123',
      loadRun: fakeLoadRun,
    })

    render(<ResultsTable />)
    const btn = screen.getByText(/Validate fresh/i)
    fireEvent.click(btn)

    await waitFor(() => {
      // At least 3 calls: run, strat detail, nautilus run
      expect(mockFetch).toHaveBeenCalled()
    })

    // The nautilus launch call must use fresh params (cache_mode none)
    const nautilusCall = mockFetch.mock.calls.find((c) => String(c[0]).includes('/nautilus/backtest/run'))
    expect(nautilusCall).toBeTruthy()
    const nautilusBody = JSON.parse(nautilusCall[1].body)
    expect(nautilusBody.cache_mode).toBe('none')
    expect(nautilusBody.execution_mode).toBe('nautilus_trade_fill')
    expect(nautilusBody.yaml_content).toBeTruthy()
    expect(nautilusBody.date_from).toBe('2026-03-10')

    // Follow-up metadata record
    const markCall = mockFetch.mock.calls.find((c) => String(c[0]).includes('/promote'))
    expect(markCall).toBeTruthy()
    const markBody = JSON.parse(markCall[1].body)
    expect(markBody.nautilus_run_id).toBe('nautilus_val_999')

    delete globalThis.fetch
  })
})

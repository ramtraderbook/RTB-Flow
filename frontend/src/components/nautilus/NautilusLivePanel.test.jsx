/**
 * Tests for NautilusLivePanel.
 *
 * Coverage:
 * - Disconnected state (isConnected: false) → shows "CONNECTING..." and
 *   "Connecting to backend..." placeholder in the main content area
 * - Connected but engine offline (isConnected: true, state.status: 'offline') →
 *   shows "ENGINE OFFLINE" and "Waiting for engine data..."
 * - Connected and running (isConnected: true, state.status: 'running') →
 *   shows "LIVE" status and the running content zone (RollingMetricsBar stub, etc.)
 *
 * Mocks:
 * - useNautilusLive → vi.fn() so each test can set its own return value via
 *   vi.mocked(useNautilusLive).mockReturnValue(...)
 * - All child components that have heavy deps (WebSocket, recharts, react-virtual)
 *   are replaced with lightweight stubs so the panel layout can be tested in isolation.
 *
 * Import paths verified against NautilusLivePanel.jsx lines 16-23:
 *   import useNautilusLive from '../../hooks/useNautilusLive'
 *   import EquityCurveChart from '../generator/EquityCurveChart'
 *   import RollingMetricsBar from './RollingMetricsBar'
 *   import TradesDetailTable from './TradesDetailTable'
 *   import SignalLog from './SignalLog'
 *   import OHLCChart from './OHLCChart'
 *   import ControlBar from './ControlBar'
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import NautilusLivePanel from './NautilusLivePanel'
import useNautilusLive from '../../hooks/useNautilusLive'
import useNautilusSessionState from '../../hooks/useNautilusSessionState'

// ── Module mocks ──────────────────────────────────────────────────────────────

vi.mock('../../hooks/useNautilusLive', () => ({
  default: vi.fn(() => ({ state: null, isConnected: false })),
}))

vi.mock('../../hooks/useNautilusSessionState', () => ({
  default: vi.fn(() => ({ state: null, isConnected: false })),
}))

// Stub child components to isolate panel layout from their dependencies
vi.mock('./ControlBar', () => ({
  default: ({ state }) => (
    <div data-testid="controlbar-stub" data-status={state?.status ?? 'null'} />
  ),
}))

vi.mock('./RollingMetricsBar', () => ({
  default: () => <div data-testid="rolling-metrics-stub" />,
}))

vi.mock('./TradesDetailTable', () => ({
  default: () => <div data-testid="trades-table-stub" />,
}))

vi.mock('./SignalLog', () => ({
  default: () => <div data-testid="signal-log-stub" />,
}))

vi.mock('./OHLCChart', () => ({
  default: () => <div data-testid="ohlc-chart-stub" />,
}))

vi.mock('../generator/EquityCurveChart', () => ({
  default: () => <div data-testid="equity-chart-stub" />,
}))

vi.mock('./ModeSelector', () => ({
  default: () => <div data-testid="mode-selector-stub" />,
}))

vi.mock('./FlattenAllButton', () => ({
  default: ({ isSessionRunning, sessionId, flattenStatus }) => (
    <div
      data-testid="flatten-all-stub"
      data-running={String(Boolean(isSessionRunning))}
      data-session-id={sessionId ?? 'null'}
      data-execution-failure-count={flattenStatus?.flatten_execution_failure_count ?? 'null'}
    />
  ),
}))

vi.mock('./ExecutionGatePanel', () => ({
  default: () => <div data-testid="gate-panel-stub" />,
}))

vi.mock('./AccountStatusPanel', () => ({
  default: () => <div data-testid="account-panel-stub" />,
}))

vi.mock('./RiskLimitConfig', () => ({
  default: () => <div data-testid="risk-limit-stub" />,
}))

vi.mock('./LiveApiTokenInput', () => ({
  default: () => <div data-testid="token-input-stub" />,
}))

// ── Shared state fixtures ─────────────────────────────────────────────────────

const RUNNING_STATE = {
  status: 'running',
  strategy: 'momentum_long.yaml',
  mode: 'mainnet',
  uptime_s: 300,
  heartbeat_ts: Date.now(),
  trade_history: [],
  signal_log: [],
  rolling_metrics: { drawdown_max_pct: 5, win_rate: 60, profit_factor: 1.5, avg_duration_s: 90 },
  equity_history: [1000, 1010],
  ohlc_5m: [],
  indicators: { vwap_session: 50100 },
  position: null,
  capital: 1000,
  pnl_pct: 1.0,
  pnl_total: 10,
}

const OFFLINE_STATE = { status: 'offline' }

// ── Helpers ───────────────────────────────────────────────────────────────────

function setHook(state, isConnected) {
  vi.mocked(useNautilusLive).mockReturnValue({ state, isConnected })
}

function setSessionHook(state, isConnected) {
  vi.mocked(useNautilusSessionState).mockReturnValue({ state, isConnected })
}

// ── Tests ─────────────────────────────────────────────────────────────────────

describe('NautilusLivePanel', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    // Reset hook to default disconnected state after each test
    vi.mocked(useNautilusLive).mockReturnValue({ state: null, isConnected: false })
  })

  describe('disconnected state (isConnected: false)', () => {
    beforeEach(() => {
      setHook(null, false)
    })

    it('renders without crash', () => {
      expect(() => render(<NautilusLivePanel />)).not.toThrow()
    })

    it('shows CONNECTING... in StatusBar', () => {
      render(<NautilusLivePanel />)
      expect(screen.getByText('CONNECTING...')).toBeInTheDocument()
    })

    it('shows "Connecting to backend..." in main content area', () => {
      render(<NautilusLivePanel />)
      expect(screen.getByText('Connecting to backend...')).toBeInTheDocument()
    })

    it('renders ControlBar stub (always present regardless of connection)', () => {
      render(<NautilusLivePanel />)
      expect(screen.getByTestId('controlbar-stub')).toBeInTheDocument()
    })

    it('does not render RollingMetricsBar when disconnected', () => {
      render(<NautilusLivePanel />)
      expect(screen.queryByTestId('rolling-metrics-stub')).not.toBeInTheDocument()
    })
  })

  describe('connected but engine offline (isConnected: true, status: offline)', () => {
    beforeEach(() => {
      setHook(OFFLINE_STATE, true)
    })

    it('shows ENGINE OFFLINE in StatusBar', () => {
      render(<NautilusLivePanel />)
      expect(screen.getByText('ENGINE OFFLINE')).toBeInTheDocument()
    })

    it('shows "Waiting for engine data..." in main content area', () => {
      render(<NautilusLivePanel />)
      expect(screen.getByText('Waiting for engine data...')).toBeInTheDocument()
    })

    it('does not render running-only sub-components', () => {
      render(<NautilusLivePanel />)
      expect(screen.queryByTestId('rolling-metrics-stub')).not.toBeInTheDocument()
      expect(screen.queryByTestId('ohlc-chart-stub')).not.toBeInTheDocument()
    })
  })

  describe('connected and running (isConnected: true, status: running)', () => {
    beforeEach(() => {
      setHook(RUNNING_STATE, true)
    })

    it('shows LIVE badge in StatusBar', () => {
      render(<NautilusLivePanel />)
      expect(screen.getByText('LIVE')).toBeInTheDocument()
    })

    it('shows strategy name in StatusBar', () => {
      render(<NautilusLivePanel />)
      expect(screen.getByText('momentum_long.yaml')).toBeInTheDocument()
    })

    it('does not show disconnected or offline placeholders', () => {
      render(<NautilusLivePanel />)
      expect(screen.queryByText('CONNECTING...')).not.toBeInTheDocument()
      expect(screen.queryByText('ENGINE OFFLINE')).not.toBeInTheDocument()
      expect(screen.queryByText('Connecting to backend...')).not.toBeInTheDocument()
      expect(screen.queryByText('Waiting for engine data...')).not.toBeInTheDocument()
    })

    it('renders RollingMetricsBar stub when running', () => {
      render(<NautilusLivePanel />)
      expect(screen.getByTestId('rolling-metrics-stub')).toBeInTheDocument()
    })

    it('renders OHLCChart stub when running', () => {
      render(<NautilusLivePanel />)
      expect(screen.getByTestId('ohlc-chart-stub')).toBeInTheDocument()
    })

    it('renders TRADES and SIGNALS tab buttons', () => {
      render(<NautilusLivePanel />)
      expect(screen.getByRole('button', { name: /TRADES/i })).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /SIGNALS/i })).toBeInTheDocument()
    })

    it('switches from Trades tab to Signals tab', async () => {
      const user = userEvent.setup()
      render(<NautilusLivePanel />)

      // Initially on trades tab — TradesDetailTable stub visible
      expect(screen.getByTestId('trades-table-stub')).toBeInTheDocument()
      expect(screen.queryByTestId('signal-log-stub')).not.toBeInTheDocument()

      // Click Signals tab
      await user.click(screen.getByRole('button', { name: /SIGNALS/i }))

      // Now SignalLog stub visible, TradesDetailTable hidden
      expect(screen.getByTestId('signal-log-stub')).toBeInTheDocument()
      expect(screen.queryByTestId('trades-table-stub')).not.toBeInTheDocument()
    })
  })
})

// ── sessionId prop — data source selection (PR2c) ─────────────────────────────

describe('NautilusLivePanel — sessionId prop', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.mocked(useNautilusLive).mockReturnValue({ state: null, isConnected: false })
    vi.mocked(useNautilusSessionState).mockReturnValue({ state: null, isConnected: false })
  })

  it('uses the WS hook when no sessionId is given (default null → legacy flow)', () => {
    setHook(RUNNING_STATE, true)
    render(<NautilusLivePanel />)
    expect(screen.getByText('LIVE')).toBeInTheDocument()
    // session hook always called but with null → no poll
    expect(vi.mocked(useNautilusSessionState)).toHaveBeenCalledWith(null)
  })

  it('uses the WS hook when sessionId is "_legacy"', () => {
    setHook(RUNNING_STATE, true)
    render(<NautilusLivePanel sessionId="_legacy" />)
    expect(screen.getByText('LIVE')).toBeInTheDocument()
    // _legacy → perSessionId = null → session hook gets null
    expect(vi.mocked(useNautilusSessionState)).toHaveBeenCalledWith(null)
  })

  it('uses the per-session hook when sessionId is a real ID', () => {
    setSessionHook(RUNNING_STATE, true)
    render(<NautilusLivePanel sessionId="momentum_long_001" />)
    expect(screen.getByText('LIVE')).toBeInTheDocument()
    expect(vi.mocked(useNautilusSessionState)).toHaveBeenCalledWith('momentum_long_001')
  })

  it('shows waiting placeholder when per-session hook returns null state', () => {
    setSessionHook(null, true)
    render(<NautilusLivePanel sessionId="some_session" />)
    expect(screen.getByText('Waiting for engine data...')).toBeInTheDocument()
  })

  it('shows CONNECTING when WS hook disconnected and no sessionId', () => {
    setHook(null, false)
    render(<NautilusLivePanel />)
    expect(screen.getByText('CONNECTING...')).toBeInTheDocument()
  })
})

// ── StatusBar mode color regression (JD ~line 86 fix) ─────────────────────────

describe('NautilusLivePanel — StatusBar mode color', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.mocked(useNautilusLive).mockReturnValue({ state: null, isConnected: false })
  })

  it('renders MAINNET in danger-red (#ef4444), not green', () => {
    setHook({ ...RUNNING_STATE, mode: 'mainnet' }, true)
    render(<NautilusLivePanel />)
    const mainnetLabel = screen.getByText('MAINNET')
    expect(mainnetLabel.style.color).toBe('rgb(239, 68, 68)') // #ef4444
    expect(mainnetLabel.style.color).not.toBe('rgb(34, 197, 94)') // #22c55e (old green)
  })

  it('renders TESTNET in amber (#f59e0b), unchanged', () => {
    setHook({ ...RUNNING_STATE, mode: 'testnet' }, true)
    render(<NautilusLivePanel />)
    const testnetLabel = screen.getByText('TESTNET')
    expect(testnetLabel.style.color).toBe('rgb(245, 158, 11)') // #f59e0b
  })

  it('renders PAPER in neutral/safe green (#22c55e), not danger-red or amber (Finding 2)', () => {
    setHook({ ...RUNNING_STATE, mode: 'paper' }, true)
    render(<NautilusLivePanel />)
    const paperLabel = screen.getByText('PAPER')
    expect(paperLabel.style.color).toBe('rgb(34, 197, 94)') // #22c55e
    expect(paperLabel.style.color).not.toBe('rgb(239, 68, 68)') // #ef4444 (danger-red)
    expect(paperLabel.style.color).not.toBe('rgb(245, 158, 11)') // #f59e0b (amber)
  })

  it('T1: renders UNKNOWN (not MAINNET) in neutral color when mode is undefined', () => {
    const { mode, ...rest } = RUNNING_STATE
    setHook({ ...rest }, true)
    render(<NautilusLivePanel />)
    expect(screen.queryByText('MAINNET')).not.toBeInTheDocument()
    const unknownLabel = screen.getByText('UNKNOWN')
    expect(unknownLabel.style.color).toBe('rgb(100, 116, 139)') // #64748b (neutral)
  })
})

// ── Reconciliation refusal + exit_wedged surfacing (paso8-real-cockpit-ui #3) ──

describe('NautilusLivePanel — reconciliation + exit_wedged', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.mocked(useNautilusLive).mockReturnValue({ state: null, isConnected: false })
  })

  it('renders a prominent RECONCILIATION REFUSED alert when the TOP-LEVEL snapshot status is reconciliation_refused (real backend shape)', () => {
    // Real shape written by scripts/run_live_nautilus.py
    // _handle_mainnet_reconciliation on refusal: status/reason are TOP-LEVEL
    // on the snapshot — there is NO nested `reconciliation` key at all (the
    // node never called node.run()).
    //
    // NOTE (JD round-2 NEW-1 C1 fix): this test hand-feeds `state` via the
    // mocked useNautilusLive hook — it proves the PANEL renders correctly
    // GIVEN that state, but does not by itself prove the WS transport can
    // actually deliver a reconciliation_refused snapshot (the WS handler
    // used to collapse it to `{"type":"offline"}`, which the real hook maps
    // to `state: null` — see the now-fixed backend handler in
    // backend_nautilus/api/live_routes.py `ws_live`). The end-to-end proof
    // that the real hook delivers this exact shape as `state` (not null)
    // lives in frontend/src/hooks/useNautilusLive.test.ts, which drives the
    // hook's actual WS message handling with a fake WebSocket transport.
    setHook(
      {
        status: 'reconciliation_refused',
        strategy: RUNNING_STATE.strategy,
        symbol: 'BTCUSDT-PERP',
        mode: 'mainnet',
        reason: 'position mismatch',
        persisted_position: { side: 'long' },
        portfolio: 'OPEN',
        heartbeat_ts: Date.now(),
        session_id: 's1',
      },
      true,
    )
    render(<NautilusLivePanel />)
    expect(screen.getByText(/reconciliation refused/i)).toBeInTheDocument()
    expect(screen.getByText('position mismatch')).toBeInTheDocument()
  })

  it('does not render the reconciliation alert on the normal-path snapshot shape (nested reconciliation.outcome, no top-level status)', () => {
    setHook({ ...RUNNING_STATE, reconciliation: { outcome: 'resume_open', persisted_position: null, portfolio: 'FLAT' } }, true)
    render(<NautilusLivePanel />)
    expect(screen.queryByText(/reconciliation refused/i)).not.toBeInTheDocument()
  })

  it('StatusBar does NOT render green LIVE when status is reconciliation_refused — shows ARM REFUSED danger state instead', () => {
    setHook(
      {
        status: 'reconciliation_refused',
        strategy: 'x',
        mode: 'mainnet',
        reason: 'position mismatch',
      },
      true,
    )
    render(<NautilusLivePanel />)
    expect(screen.queryByText('LIVE')).not.toBeInTheDocument()
    expect(screen.getByText(/ARM REFUSED/i)).toBeInTheDocument()
  })

  it('treats status="exit_wedged" as ALIVE — running content renders, not the waiting placeholder', () => {
    setHook({ ...RUNNING_STATE, status: 'exit_wedged' }, true)
    render(<NautilusLivePanel />)
    expect(screen.queryByText('Waiting for engine data...')).not.toBeInTheDocument()
    expect(screen.getByTestId('rolling-metrics-stub')).toBeInTheDocument()
  })

  it('shows a prominent EXIT WEDGED alarm banner when status="exit_wedged"', () => {
    setHook({ ...RUNNING_STATE, status: 'exit_wedged' }, true)
    render(<NautilusLivePanel />)
    expect(screen.getByText(/exit wedged/i)).toBeInTheDocument()
  })

  it('does not show the exit_wedged banner when running normally', () => {
    setHook({ ...RUNNING_STATE, status: 'running' }, true)
    render(<NautilusLivePanel />)
    expect(screen.queryByText(/exit wedged/i)).not.toBeInTheDocument()
  })

  // JD round-2 NEW-2: StatusBar must not show the confident green "LIVE"
  // pulse during exit_wedged — that would contradict the red ExitWedgedAlert
  // banner rendered right above it (mixed signal).
  it('StatusBar renders an amber "LIVE (WEDGED)" label, not plain green LIVE, when status="exit_wedged"', () => {
    setHook({ ...RUNNING_STATE, status: 'exit_wedged' }, true)
    render(<NautilusLivePanel />)
    expect(screen.queryByText('LIVE')).not.toBeInTheDocument()
    const wedgedLabel = screen.getByText(/LIVE \(WEDGED\)/i)
    expect(wedgedLabel).toBeInTheDocument()
    expect(wedgedLabel).toHaveStyle({ color: '#f59e0b' })
  })

  it('StatusBar renders plain green LIVE (not wedged label) when status="running"', () => {
    setHook({ ...RUNNING_STATE, status: 'running' }, true)
    render(<NautilusLivePanel />)
    expect(screen.getByText('LIVE')).toBeInTheDocument()
    expect(screen.queryByText(/LIVE \(WEDGED\)/i)).not.toBeInTheDocument()
  })
})

// ── Mainnet running danger chrome (paso8-real-cockpit-ui #6) ───────────────────

describe('NautilusLivePanel — mainnet running danger chrome', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.mocked(useNautilusLive).mockReturnValue({ state: null, isConnected: false })
  })

  it('shows a "LIVE MAINNET — REAL CAPITAL" banner when the RUNNING session mode is mainnet', () => {
    setHook({ ...RUNNING_STATE, mode: 'mainnet' }, true)
    render(<NautilusLivePanel />)
    expect(screen.getByText(/live mainnet.*real capital/i)).toBeInTheDocument()
  })

  it('does not show the mainnet banner for a running testnet session', () => {
    setHook({ ...RUNNING_STATE, mode: 'testnet' }, true)
    render(<NautilusLivePanel />)
    expect(screen.queryByText(/live mainnet.*real capital/i)).not.toBeInTheDocument()
  })

  it('does not show the mainnet banner for a running paper session', () => {
    setHook({ ...RUNNING_STATE, mode: 'paper' }, true)
    render(<NautilusLivePanel />)
    expect(screen.queryByText(/live mainnet.*real capital/i)).not.toBeInTheDocument()
  })
})

// ── Flatten status thread-through (paso8-real-cockpit-ui #2) ───────────────────

describe('NautilusLivePanel — flattenStatus thread-through', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.mocked(useNautilusLive).mockReturnValue({ state: null, isConnected: false })
  })

  it('passes the snapshot flatten_* fields into FlattenAllButton', () => {
    setHook({ ...RUNNING_STATE, flatten_execution_failure_count: 3 }, true)
    render(<NautilusLivePanel />)
    expect(screen.getByTestId('flatten-all-stub')).toHaveAttribute('data-execution-failure-count', '3')
  })
})

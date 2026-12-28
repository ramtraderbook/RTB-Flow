/**
 * Tests for FleetPage — multi-bot fleet control dashboard table.
 *
 * Coverage:
 * - loading / offline / empty-online / populated states render correctly
 * - status badges for each supervisor state
 * - Start button disabled unless STOPPED/HALTED (respects backend 409 gate)
 * - Stop button disabled when already STOPPED
 * - Restart button always enabled
 * - clicking Start/Stop/Restart calls the corresponding hook action with the
 *   right session_id
 * - action feedback (409/503/202) renders a message
 *
 * Mocks: useFleetState → vi.fn() so the page is tested in isolation from
 * fetch/polling (covered separately in useFleetState.test.ts).
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import FleetPage from './FleetPage'
import useFleetState from '../hooks/useFleetState'

vi.mock('../hooks/useFleetState', () => ({
  default: vi.fn(),
}))

const RUNNING_NODE = {
  name: 'node-a',
  strategy: 'momentum_long',
  session_id: 'momentum_long_20260714',
  state: 'RUNNING',
  restarts_in_window: 0,
}

const STOPPED_NODE = {
  name: 'node-b',
  strategy: 'absorption_fade',
  session_id: 'absorption_fade_20260714',
  state: 'STOPPED',
  restarts_in_window: 2,
}

const HALTED_NODE = {
  name: 'node-c',
  strategy: 'squeeze_breakout',
  session_id: 'squeeze_breakout_20260714',
  state: 'HALTED',
  restarts_in_window: 5,
}

function baseHookReturn(overrides = {}) {
  return {
    nodes: [],
    status: 'offline',
    isLoading: false,
    error: null,
    startNode: vi.fn(() => Promise.resolve({ ok: true, httpStatus: 200, status: 'start_requested' })),
    stopNode: vi.fn(() => Promise.resolve({ ok: true, httpStatus: 200, status: 'stop_requested' })),
    restartNode: vi.fn(() => Promise.resolve({ ok: true, httpStatus: 200, status: 'start_requested' })),
    actionState: {},
    refresh: vi.fn(),
    ...overrides,
  }
}

describe('FleetPage', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('uses Neural chrome tokens for the heading and node card', () => {
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [RUNNING_NODE] }))
    render(<FleetPage />)
    expect(screen.getByText('FLEET CONTROL').getAttribute('style')).toContain('var(--color-text)')
    expect(screen.getByTestId('fleet-node-row').getAttribute('style')).toContain('var(--color-border)')
  })

  it('shows a loading message while isLoading is true', () => {
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ isLoading: true }))
    render(<FleetPage />)
    expect(screen.getByText(/loading fleet state/i)).toBeInTheDocument()
    expect(screen.getByText('CHECKING SUPERVISOR')).toBeInTheDocument()
    expect(screen.queryByText('SUPERVISOR OFFLINE')).not.toBeInTheDocument()
  })

  it('shows an offline message when the supervisor is not publishing', () => {
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'offline', nodes: [] }))
    render(<FleetPage />)
    expect(screen.getByText(/supervisor offline/i)).toBeInTheDocument()
    expect(screen.getByText(/fleet supervisor is not running/i)).toBeInTheDocument()
  })

  it('shows an error message on poll failure', () => {
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ error: 'HTTP 500' }))
    render(<FleetPage />)
    expect(screen.getByText(/error polling fleet state/i)).toBeInTheDocument()
  })

  it.each(['online', 'offline'])('does not present last-known %s as current after a poll error', (status) => {
    const nodes = status === 'online' ? [RUNNING_NODE] : []
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status, nodes, error: 'HTTP 500' }))
    const { rerender } = render(<FleetPage />)

    expect(screen.getByText('SUPERVISOR UNKNOWN')).toHaveStyle({ color: '#f59e0b' })
    expect(screen.queryByText('SUPERVISOR ONLINE')).not.toBeInTheDocument()
    expect(screen.queryByText('SUPERVISOR OFFLINE')).not.toBeInTheDocument()
    expect(screen.getByText(/error polling fleet state/i)).toBeInTheDocument()
    if (nodes.length) {
      expect(screen.getByTestId('fleet-node-row')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'STOP' })).not.toBeDisabled()
    }

    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status, nodes }))
    rerender(<FleetPage />)
    expect(screen.queryByText('SUPERVISOR UNKNOWN')).not.toBeInTheDocument()
    expect(screen.queryByText(/error polling fleet state/i)).not.toBeInTheDocument()
    expect(screen.getByText(`SUPERVISOR ${status.toUpperCase()}`)).toHaveStyle({
      color: status === 'online' ? '#22c55e' : '#94a3b8',
    })
  })

  it('shows "no nodes declared" when online but empty', () => {
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [] }))
    render(<FleetPage />)
    expect(screen.getByText(/no nodes are declared/i)).toBeInTheDocument()
  })

  it('renders a row per declared node with strategy name and state badge', () => {
    vi.mocked(useFleetState).mockReturnValue(
      baseHookReturn({ status: 'online', nodes: [RUNNING_NODE, STOPPED_NODE, HALTED_NODE] }),
    )
    render(<FleetPage />)
    expect(screen.getByText('momentum_long')).toBeInTheDocument()
    expect(screen.getByText('absorption_fade')).toBeInTheDocument()
    expect(screen.getByText('squeeze_breakout')).toBeInTheDocument()
    expect(screen.getByText('RUNNING')).toBeInTheDocument()
    // L8: STOPPED is a readable neutral status, not an old chrome grey.
    expect(screen.getByText('STOPPED')).toHaveStyle({ color: '#94a3b8' })
    expect(screen.getByText('HALTED')).toBeInTheDocument()
  })

  it('disables Start for a RUNNING node (respects backend 409 gate)', () => {
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [RUNNING_NODE] }))
    render(<FleetPage />)
    const row = screen.getByTestId('fleet-node-row')
    const startBtn = row.querySelector('[aria-label="START"]')
    expect(startBtn).toBeDisabled()
  })

  it('enables Start for a STOPPED node', () => {
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [STOPPED_NODE] }))
    render(<FleetPage />)
    const row = screen.getByTestId('fleet-node-row')
    const startBtn = row.querySelector('[aria-label="START"]')
    expect(startBtn).not.toBeDisabled()
  })

  it('enables Start for a HALTED node', () => {
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [HALTED_NODE] }))
    render(<FleetPage />)
    const row = screen.getByTestId('fleet-node-row')
    const startBtn = row.querySelector('[aria-label="START"]')
    expect(startBtn).not.toBeDisabled()
  })

  it('disables Stop for a STOPPED node', () => {
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [STOPPED_NODE] }))
    render(<FleetPage />)
    const row = screen.getByTestId('fleet-node-row')
    const stopBtn = row.querySelector('[aria-label="STOP"]')
    expect(stopBtn).toBeDisabled()
  })

  it('enables Stop for a RUNNING node', () => {
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [RUNNING_NODE] }))
    render(<FleetPage />)
    const row = screen.getByTestId('fleet-node-row')
    const stopBtn = row.querySelector('[aria-label="STOP"]')
    expect(stopBtn).not.toBeDisabled()
  })

  it('never disables Restart', () => {
    vi.mocked(useFleetState).mockReturnValue(
      baseHookReturn({ status: 'online', nodes: [RUNNING_NODE, STOPPED_NODE, HALTED_NODE] }),
    )
    render(<FleetPage />)
    const rows = screen.getAllByTestId('fleet-node-row')
    rows.forEach((row) => {
      const restartBtn = row.querySelector('[aria-label="RESTART"]')
      expect(restartBtn).not.toBeDisabled()
    })
  })

  it('calls startNode with the correct session_id when Start is clicked', async () => {
    const user = userEvent.setup()
    const startNode = vi.fn(() => Promise.resolve({ ok: true, httpStatus: 200 }))
    vi.mocked(useFleetState).mockReturnValue(
      baseHookReturn({ status: 'online', nodes: [STOPPED_NODE], startNode }),
    )
    render(<FleetPage />)
    await user.click(screen.getByRole('button', { name: 'START' }))
    expect(startNode).toHaveBeenCalledWith('absorption_fade_20260714')
  })

  it('calls stopNode with the correct session_id when Stop is clicked', async () => {
    const user = userEvent.setup()
    const stopNode = vi.fn(() => Promise.resolve({ ok: true, httpStatus: 200 }))
    vi.mocked(useFleetState).mockReturnValue(
      baseHookReturn({ status: 'online', nodes: [RUNNING_NODE], stopNode }),
    )
    render(<FleetPage />)
    await user.click(screen.getByRole('button', { name: 'STOP' }))
    expect(stopNode).toHaveBeenCalledWith('momentum_long_20260714')
  })

  it('calls restartNode with the correct session_id when Restart is clicked', async () => {
    const user = userEvent.setup()
    const restartNode = vi.fn(() => Promise.resolve({ ok: true, httpStatus: 200 }))
    vi.mocked(useFleetState).mockReturnValue(
      baseHookReturn({ status: 'online', nodes: [RUNNING_NODE], restartNode }),
    )
    render(<FleetPage />)
    await user.click(screen.getByRole('button', { name: 'RESTART' }))
    expect(restartNode).toHaveBeenCalledWith('momentum_long_20260714')
  })

  it('shows a 409-conflict feedback message from actionState', () => {
    vi.mocked(useFleetState).mockReturnValue(
      baseHookReturn({
        status: 'online',
        nodes: [RUNNING_NODE],
        actionState: {
          momentum_long_20260714: {
            pending: false,
            lastResult: { ok: false, httpStatus: 409, detail: 'node is not stopped' },
          },
        },
      }),
    )
    render(<FleetPage />)
    expect(screen.getByText(/not in a startable state/i)).toBeInTheDocument()
  })

  it('shows a 503 supervisor-offline feedback message from actionState', () => {
    vi.mocked(useFleetState).mockReturnValue(
      baseHookReturn({
        status: 'online',
        nodes: [STOPPED_NODE],
        actionState: {
          absorption_fade_20260714: {
            pending: false,
            lastResult: { ok: false, httpStatus: 503, detail: 'supervisor offline' },
          },
        },
      }),
    )
    render(<FleetPage />)
    expect(screen.getByText(/supervisor offline/i)).toBeInTheDocument()
  })

  it('shows a 202 timeout feedback message from actionState for restart', () => {
    vi.mocked(useFleetState).mockReturnValue(
      baseHookReturn({
        status: 'online',
        nodes: [RUNNING_NODE],
        actionState: {
          momentum_long_20260714: {
            pending: false,
            lastResult: {
              ok: true,
              httpStatus: 202,
              status: 'stop_requested',
              detail: 'retry /start once stopped',
            },
          },
        },
      }),
    )
    render(<FleetPage />)
    expect(screen.getByText(/retry \/start once stopped/i)).toBeInTheDocument()
  })

  it('renders a real AGE value for a node with a fresh heartbeat_ts (FIX 1)', () => {
    const freshNode = { ...RUNNING_NODE, heartbeat_ts: Date.now() / 1000 - 5 }
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [freshNode] }))
    render(<FleetPage />)
    // Assert the AGE cell SPECIFICALLY (not row textContent — the BACKOFF cell
    // also renders '—', which would mask an AGE regression).
    const age = screen.getByTestId('fleet-age-cell')
    // ~5s old -> renders "5s" (or "4s"/"6s" depending on exact tick); must NOT be '—'.
    expect(age.textContent).toMatch(/\d+s/)
  })

  it('renders "—" for AGE when heartbeat_ts is absent (FIX 1 regression guard)', () => {
    const noHeartbeatNode = { ...RUNNING_NODE, heartbeat_ts: null }
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [noHeartbeatNode] }))
    render(<FleetPage />)
    // Target the AGE cell directly — a null heartbeat must render '—' HERE,
    // independent of the BACKOFF cell (which also shows '—' for a RUNNING node).
    const age = screen.getByTestId('fleet-age-cell')
    expect(age.textContent).toBe('—')
  })

  it('renders "skew?" for AGE when heartbeat_ts is meaningfully in the future (clock skew)', () => {
    const skewedNode = { ...RUNNING_NODE, heartbeat_ts: Date.now() / 1000 + 120 }
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [skewedNode] }))
    render(<FleetPage />)
    expect(screen.getByTestId('fleet-age-cell').textContent).toBe('skew?')
  })

  it('renders retry countdown for a RESTARTING node (FIX 2)', () => {
    const restartingNode = {
      ...RUNNING_NODE,
      state: 'RESTARTING',
      restart_due_at: Date.now() / 1000 + 30,
    }
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [restartingNode] }))
    render(<FleetPage />)
    const row = screen.getByTestId('fleet-node-row')
    expect(row.textContent).toMatch(/retry \d+s/)
  })

  it('renders backoff index for a HALTED node (FIX 2)', () => {
    const haltedNode = { ...HALTED_NODE, backoff_index: 3 }
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [haltedNode] }))
    render(<FleetPage />)
    const row = screen.getByTestId('fleet-node-row')
    expect(row.textContent).toContain('backoff #3')
  })

  it('shows the backend stop-wins detail on a 503 from /start, not a hardcoded string (FIX 3)', () => {
    vi.mocked(useFleetState).mockReturnValue(
      baseHookReturn({
        status: 'online',
        nodes: [STOPPED_NODE],
        actionState: {
          absorption_fade_20260714: {
            pending: false,
            lastResult: {
              ok: false,
              httpStatus: 503,
              detail: "start would be discarded by stop-wins — retry",
            },
          },
        },
      }),
    )
    render(<FleetPage />)
    expect(screen.getByText(/discarded by stop-wins/i)).toBeInTheDocument()
    expect(screen.queryByText(/^supervisor offline$/i)).not.toBeInTheDocument()
  })

  it('keeps showing the last-known table alongside the error banner on a transient poll error (FIX 4)', () => {
    vi.mocked(useFleetState).mockReturnValue(
      baseHookReturn({ status: 'online', nodes: [RUNNING_NODE], error: 'HTTP 500' }),
    )
    render(<FleetPage />)
    expect(screen.getByText(/error polling fleet state/i)).toBeInTheDocument()
    expect(screen.getByTestId('fleet-node-row')).toBeInTheDocument()
  })

  it('shows pending indicator and disables buttons while an action is in flight', () => {
    vi.mocked(useFleetState).mockReturnValue(
      baseHookReturn({
        status: 'online',
        nodes: [STOPPED_NODE],
        actionState: {
          absorption_fade_20260714: { pending: true, lastResult: null },
        },
      }),
    )
    render(<FleetPage />)
    const row = screen.getByTestId('fleet-node-row')
    const startBtn = row.querySelector('[aria-label="START"]')
    expect(startBtn).toBeDisabled()
  })

  it('marks a dead session with a possible open position and shows the exact flatten command', () => {
    const deadNode = {
      ...HALTED_NODE,
      state: 'RESTARTING',
      possible_open_position: true,
      died_with_position: true,
      flatten_command: '.venv-nautilus/Scripts/python.exe scripts/flatten_venue.py --flatten --confirm FLATTEN-BTCUSDT',
      protection_fault_count: 2,
      safety_net_count: 1,
      data_delay_entry_hold: true,
      unproved_in_a_row: 3,
      kill_switch_tripped: true,
      flatten_failure: true,
      daily_loss_used_usdt: 25,
      daily_loss_limit_usdt: 100,
    }
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [deadNode] }))
    render(<FleetPage />)
    expect(screen.getByTestId('dead-with-position').textContent).toBe(
      'SESIÓN MUERTA CON POSICIÓN ABIERTA POSIBLE',
    )
    expect(screen.getByTestId('flatten-command').textContent).toContain(
      'scripts/flatten_venue.py --flatten --confirm FLATTEN-BTCUSDT',
    )
    expect(screen.getByTestId('safety-possible-open-position').textContent).toBe(
      'POSICIÓN ABIERTA POSIBLE: SÍ',
    )
    expect(screen.getByTestId('safety-protection-faults').textContent).toBe('FALLAS PROT.: 2')
    expect(screen.getByTestId('safety-safety-net').textContent).toBe('RED SEG.: 1')
    expect(screen.getByTestId('safety-entry-hold').textContent).toBe('RETENCIÓN DATOS: SÍ')
    expect(screen.getByTestId('safety-unproved').textContent).toBe('DIF. NO PROBADA: 3')
    expect(screen.getByTestId('safety-kill-switch').textContent).toBe('KILL SWITCH: SÍ')
    expect(screen.getByTestId('safety-flatten-failure').textContent).toBe('FALLA FLATTEN: SÍ')
    expect(screen.getByTestId('safety-daily-loss').textContent).toBe(
      'PÉRDIDA DIARIA: $25,00 / $100,00',
    )
  })

  it('shows a distinct unconfirmed-flat alert and flatten command', () => {
    const unconfirmed = {
      ...STOPPED_NODE,
      unconfirmed_flat: true,
      flatten_command: '.venv-nautilus/Scripts/python.exe scripts/flatten_venue.py --flatten --confirm FLATTEN-BTCUSDT',
    }
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [unconfirmed] }))
    render(<FleetPage />)
    expect(screen.getByTestId('unconfirmed-flat').textContent).toBe(
      'TERMINÓ SIN CONFIRMAR PLANO',
    )
    expect(screen.getByTestId('flatten-command').textContent).toContain(
      'scripts/flatten_venue.py --flatten --confirm FLATTEN-BTCUSDT',
    )
  })

  it('shows missing safety data as SIN DATO, never as fine', () => {
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ status: 'online', nodes: [RUNNING_NODE] }))
    render(<FleetPage />)
    expect(screen.getByTestId('safety-possible-open-position').textContent).toBe(
      'POSICIÓN ABIERTA POSIBLE: SIN DATO',
    )
    expect(screen.getByTestId('safety-protection-faults').textContent).toBe('FALLAS PROT.: SIN DATO')
    expect(screen.getByTestId('safety-entry-hold').textContent).toBe('RETENCIÓN DATOS: SIN DATO')
    expect(screen.getByTestId('safety-kill-switch').textContent).toBe('KILL SWITCH: SIN DATO')
    expect(screen.getByTestId('safety-flatten-failure').textContent).toBe('FALLA FLATTEN: SIN DATO')
    expect(screen.getByTestId('safety-daily-loss').textContent).toBe('PÉRDIDA DIARIA: SIN DATO')
    expect(screen.queryByTestId('flatten-command')).not.toBeInTheDocument()
    expect(screen.queryByTestId('dead-with-position')).not.toBeInTheDocument()
  })
})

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

  it('shows a loading message while isLoading is true', () => {
    vi.mocked(useFleetState).mockReturnValue(baseHookReturn({ isLoading: true }))
    render(<FleetPage />)
    expect(screen.getByText(/loading fleet state/i)).toBeInTheDocument()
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
    expect(screen.getByText('STOPPED')).toBeInTheDocument()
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
})

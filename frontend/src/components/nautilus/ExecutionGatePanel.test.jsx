/**
 * Tests for ExecutionGatePanel — read-only ExecutionGate status panel.
 *
 * Coverage:
 * - renders enabled/dry_run/caps from useExecutionGate hook data
 * - shows a "kill switch tripped" indicator when enabled=false and a trip
 *   flag is present
 * - renders no input/toggle/button that issues a mutating request
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import ExecutionGatePanel from './ExecutionGatePanel'
import useExecutionGate from '../../hooks/useExecutionGate'

vi.mock('../../hooks/useExecutionGate', () => ({
  default: vi.fn(() => ({ gateStatus: null, isLoading: true })),
}))

describe('ExecutionGatePanel', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders enabled/dry_run/caps from the hook data', () => {
    vi.mocked(useExecutionGate).mockReturnValue({
      gateStatus: {
        enabled: true,
        dry_run: false,
        max_position_usdt: 100,
        max_daily_loss_usdt: 25,
        max_leverage: 3,
        allowed_symbols: ['BTCUSDT'],
        kill_switch_tripped: false,
      },
      isLoading: false,
    })

    render(<ExecutionGatePanel />)
    expect(screen.getByText('true')).toBeInTheDocument()
    expect(screen.getByText('false')).toBeInTheDocument()
    expect(screen.getByText('100')).toBeInTheDocument()
    expect(screen.getByText('25')).toBeInTheDocument()
    expect(screen.getByText('3')).toBeInTheDocument()
    expect(screen.getByText('BTCUSDT')).toBeInTheDocument()
  })

  it('shows a "kill switch tripped" indicator when enabled=false and tripped is set', () => {
    vi.mocked(useExecutionGate).mockReturnValue({
      gateStatus: {
        enabled: false,
        dry_run: true,
        kill_switch_tripped: true,
      },
      isLoading: false,
    })

    render(<ExecutionGatePanel />)
    expect(screen.getByText(/kill switch tripped/i)).toBeInTheDocument()
  })

  it('does not show the tripped indicator when enabled=false but no trip flag is present', () => {
    vi.mocked(useExecutionGate).mockReturnValue({
      gateStatus: { enabled: false, dry_run: true },
      isLoading: false,
    })

    render(<ExecutionGatePanel />)
    expect(screen.queryByText(/kill switch tripped/i)).not.toBeInTheDocument()
  })

  it('renders no input, toggle, or button (read-only, no mutating controls)', () => {
    vi.mocked(useExecutionGate).mockReturnValue({
      gateStatus: { enabled: true, dry_run: false },
      isLoading: false,
    })

    render(<ExecutionGatePanel />)
    expect(screen.queryAllByRole('button')).toHaveLength(0)
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0)
    expect(screen.queryAllByRole('textbox')).toHaveLength(0)
  })

  it('renders a visible STALE/UNAVAILABLE indicator and reduced opacity when the hook reports isStale, even with last-good enabled=true data', () => {
    vi.mocked(useExecutionGate).mockReturnValue({
      gateStatus: { enabled: true, dry_run: false, max_position_usdt: 100 },
      isLoading: false,
      isStale: true,
    })

    const { container } = render(<ExecutionGatePanel />)
    expect(screen.getByText(/stale.*unavailable/i)).toBeInTheDocument()
    const panel = container.firstChild
    expect(panel.style.opacity).toBe('0.5')
  })

  it('does not show the stale indicator when isStale is false', () => {
    vi.mocked(useExecutionGate).mockReturnValue({
      gateStatus: { enabled: true, dry_run: false },
      isLoading: false,
      isStale: false,
    })

    render(<ExecutionGatePanel />)
    expect(screen.queryByText(/stale.*unavailable/i)).not.toBeInTheDocument()
  })
})

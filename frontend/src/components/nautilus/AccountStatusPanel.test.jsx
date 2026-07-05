/**
 * Tests for AccountStatusPanel — read-only account/balance/connection panel.
 *
 * Coverage:
 * - renders balance/equity from useAccountStatus hook data
 * - renders no input/toggle/button that issues a mutating request
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import AccountStatusPanel from './AccountStatusPanel'
import useAccountStatus from '../../hooks/useAccountStatus'

vi.mock('../../hooks/useAccountStatus', () => ({
  default: vi.fn(() => ({ accountStatus: null, isLoading: true })),
}))

describe('AccountStatusPanel', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders balance/equity from the hook data', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: { balance: 1000, equity: 1050, connected: true },
      isLoading: false,
    })

    render(<AccountStatusPanel />)
    expect(screen.getByText('$1.000,00')).toBeInTheDocument()
    expect(screen.getByText('$1.050,00')).toBeInTheDocument()
    expect(screen.getByText('CONNECTED')).toBeInTheDocument()
  })

  it('shows DISCONNECTED when connected is false', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: { balance: 1000, equity: 1050, connected: false },
      isLoading: false,
    })

    render(<AccountStatusPanel />)
    expect(screen.getByText('DISCONNECTED')).toBeInTheDocument()
  })

  it('renders no input, toggle, or button (read-only, no mutating controls)', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: { balance: 1000, equity: 1050, connected: true },
      isLoading: false,
    })

    render(<AccountStatusPanel />)
    expect(screen.queryAllByRole('button')).toHaveLength(0)
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0)
    expect(screen.queryAllByRole('textbox')).toHaveLength(0)
  })

  it('renders a visible STALE/UNAVAILABLE indicator and reduced opacity when the hook reports isStale, even with last-good connected=true data', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: { balance: 1000, equity: 1050, connected: true },
      isLoading: false,
      isStale: true,
    })

    const { container } = render(<AccountStatusPanel />)
    expect(screen.getByText(/stale.*unavailable/i)).toBeInTheDocument()
    const panel = container.firstChild
    expect(panel.style.opacity).toBe('0.5')
  })

  it('does not show the stale indicator when isStale is false', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: { balance: 1000, equity: 1050, connected: true },
      isLoading: false,
      isStale: false,
    })

    render(<AccountStatusPanel />)
    expect(screen.queryByText(/stale.*unavailable/i)).not.toBeInTheDocument()
  })
})

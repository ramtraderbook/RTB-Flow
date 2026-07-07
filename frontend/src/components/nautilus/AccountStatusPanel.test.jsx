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

  it('shows a VENUE badge (distinct styling) when source is "venue"', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: { balance: 1000, equity: 1050, connected: true, source: 'venue' },
      isLoading: false,
    })

    render(<AccountStatusPanel />)
    expect(screen.getByText('VENUE')).toBeInTheDocument()
  })

  it('shows an INTERNAL LEDGER badge, visually distinct from VENUE, when source is "internal_ledger"', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: { balance: 1000, equity: 1050, connected: true, source: 'internal_ledger' },
      isLoading: false,
    })

    render(<AccountStatusPanel />)
    const badge = screen.getByText('INTERNAL LEDGER')
    expect(badge).toBeInTheDocument()
    // Never render the paper/fallback badge with the same color as the venue badge.
    expect(badge.style.color).not.toBe('rgb(74, 222, 128)')
  })

  it('shows STALE (DEGRADED) — not CONNECTED — when backend connected=true but data_stale=true', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: { balance: 1000, equity: 1050, connected: true, data_stale: true },
      isLoading: false,
    })

    render(<AccountStatusPanel />)
    expect(screen.queryByText('CONNECTED')).not.toBeInTheDocument()
    expect(screen.getByText('STALE (DEGRADED)')).toBeInTheDocument()
  })

  it('shows CONNECTED only when connected=true AND data_stale is not true', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: { balance: 1000, equity: 1050, connected: true, data_stale: false },
      isLoading: false,
    })

    render(<AccountStatusPanel />)
    expect(screen.getByText('CONNECTED')).toBeInTheDocument()
  })

  it('renders a relative "last data" readout from last_data_ts', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: {
        balance: 1000,
        equity: 1050,
        connected: true,
        last_data_ts: Date.now() - 5000,
      },
      isLoading: false,
    })

    render(<AccountStatusPanel />)
    expect(screen.getByText(/\d+s ago/)).toBeInTheDocument()
  })

  it('renders "—" for last data when last_data_ts is absent', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: { balance: 1000, equity: 1050, connected: true },
      isLoading: false,
    })

    render(<AccountStatusPanel />)
    expect(screen.getByText('LAST DATA').parentElement).toHaveTextContent('—')
  })

  // ── W3: hook-level poll-failure staleness must not show green CONNECTED ──

  it('W3: does NOT render CONNECTED when isStale is true, even with a last-good connected=true snapshot', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: { balance: 1000, equity: 1050, connected: true },
      isLoading: false,
      isStale: true,
    })

    render(<AccountStatusPanel />)
    expect(screen.queryByText('CONNECTED')).not.toBeInTheDocument()
    // A degraded label must be shown instead in the CONNECTION cell
    // (consistent with the STALE/UNAVAILABLE badge + reduced opacity
    // already asserted above).
    expect(screen.getByText('STALE / NO DATA')).toBeInTheDocument()
  })

  // ── T2: absent/unknown source must never render as a bare, unlabeled number ──

  it('T2: shows an "UNKNOWN SOURCE" muted badge when source is absent', () => {
    vi.mocked(useAccountStatus).mockReturnValue({
      accountStatus: { balance: 1000, equity: 1050, connected: true },
      isLoading: false,
    })

    render(<AccountStatusPanel />)
    const badge = screen.getByText('UNKNOWN SOURCE')
    expect(badge).toBeInTheDocument()
    // Muted — distinct from both the VENUE (green) and INTERNAL LEDGER (amber) badges.
    expect(badge.style.color).not.toBe('rgb(74, 222, 128)')
    expect(badge.style.color).not.toBe('rgb(245, 158, 11)')
  })
})

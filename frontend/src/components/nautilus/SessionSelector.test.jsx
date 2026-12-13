/**
 * Tests for SessionSelector and the multi-session integration in NautilusLivePage.
 *
 * Coverage:
 * - SessionSelector renders sessions, shows correct status badges
 * - SessionSelector fires onSelect when a session row is clicked
 * - SessionSelector shows loading state
 * - SessionSelector shows empty-state when no sessions
 * - NautilusLivePage: single-session (≤1) → no selector, panel uses null sessionId (legacy WS)
 * - NautilusLivePage: multi-session (≥2) → selector visible, clicking switches panel sessionId
 * - NautilusLivePanel: sessionId prop controls which hook provides state (per-session REST hook)
 *
 * Mocks:
 * - useNautilusSessions → vi.fn() for page-level tests
 * - useNautilusLive → vi.fn() for panel-level tests (existing contract preserved)
 * - useNautilusSessionState → vi.fn() for panel-level per-session tests
 * - NautilusLivePanel inside page tests → stub to avoid heavy deps
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import SessionSelector from './SessionSelector'

// ── Shared fixtures ───────────────────────────────────────────────────────────

const RUNNING_SESSION = {
  session_id: 'momentum_long_20260623',
  strategy: 'momentum_long',
  status: 'running',
  heartbeat_ts: Date.now(),
  fresh: true,
  capital: 1000.0,
  pnl_pct: 0.5,
  position: null,
}

const HALTED_SESSION = {
  session_id: 'absorption_fade_001',
  strategy: 'absorption_fade',
  status: 'halted',
  heartbeat_ts: null,
  fresh: false,
  capital: 800.0,
  pnl_pct: -1.2,
  position: null,
}

const OFFLINE_SESSION = {
  session_id: 'squeeze_old',
  strategy: 'squeeze_breakout',
  status: 'offline',
  heartbeat_ts: null,
  fresh: false,
  capital: 500.0,
  pnl_pct: 0.0,
  position: null,
}

const REFUSED_SESSION = {
  session_id: 'momentum_long_refused',
  strategy: 'momentum_long_mainnet',
  status: 'refused',
  heartbeat_ts: Date.now(),
  fresh: false,
  capital: 1000.0,
  pnl_pct: 0.0,
  position: null,
}

// ── SessionSelector tests ─────────────────────────────────────────────────────

describe('SessionSelector', () => {
  it('renders without crashing when sessions is empty', () => {
    expect(() =>
      render(<SessionSelector sessions={[]} selectedId={null} onSelect={() => {}} isLoading={false} />)
    ).not.toThrow()
  })

  it('shows loading state when isLoading is true', () => {
    render(<SessionSelector sessions={[]} selectedId={null} onSelect={() => {}} isLoading={true} />)
    expect(screen.getByText(/scanning sessions/i)).toBeInTheDocument()
  })

  it('shows empty-state message when no sessions and not loading', () => {
    render(<SessionSelector sessions={[]} selectedId={null} onSelect={() => {}} isLoading={false} />)
    expect(screen.getByText(/no sessions found/i)).toBeInTheDocument()
  })

  it('renders a row for each session', () => {
    render(
      <SessionSelector
        sessions={[RUNNING_SESSION, HALTED_SESSION]}
        selectedId={null}
        onSelect={() => {}}
        isLoading={false}
      />
    )
    expect(screen.getByText('momentum_long')).toBeInTheDocument()
    expect(screen.getByText('absorption_fade')).toBeInTheDocument()
  })

  it('shows RUNNING badge for running session', () => {
    render(
      <SessionSelector
        sessions={[RUNNING_SESSION]}
        selectedId={null}
        onSelect={() => {}}
        isLoading={false}
      />
    )
    expect(screen.getByText('RUNNING')).toBeInTheDocument()
  })

  it('shows HALTED badge for halted session', () => {
    render(
      <SessionSelector
        sessions={[HALTED_SESSION]}
        selectedId={null}
        onSelect={() => {}}
        isLoading={false}
      />
    )
    expect(screen.getByText('HALTED')).toBeInTheDocument()
  })

  it('shows OFFLINE badge for offline session', () => {
    render(
      <SessionSelector
        sessions={[OFFLINE_SESSION]}
        selectedId={null}
        onSelect={() => {}}
        isLoading={false}
      />
    )
    const badge = screen.getByText('OFFLINE')
    expect(badge).toBeInTheDocument()
    // L8: offline remains neutral, but uses the readable data-neutral grey.
    expect(badge.style.color).toBe('rgb(148, 163, 184)')
  })

  it('calls onSelect with the correct session_id when a row is clicked', async () => {
    const onSelect = vi.fn()
    const user = userEvent.setup()
    render(
      <SessionSelector
        sessions={[RUNNING_SESSION, HALTED_SESSION]}
        selectedId={null}
        onSelect={onSelect}
        isLoading={false}
      />
    )
    await user.click(screen.getByText('absorption_fade'))
    expect(onSelect).toHaveBeenCalledWith('absorption_fade_001')
  })

  it('highlights the selected session row', () => {
    const { container } = render(
      <SessionSelector
        sessions={[RUNNING_SESSION, HALTED_SESSION]}
        selectedId="momentum_long_20260623"
        onSelect={() => {}}
        isLoading={false}
      />
    )
    // The selected row uses the Neural selection surface.
    const rows = container.querySelectorAll('[role="button"]')
    expect(rows.length).toBe(2)
    const selectedStyle = rows[0].getAttribute('style') ?? ''
    expect(selectedStyle).toContain('var(--color-panel)')
  })

  it('sorts running sessions before halted and offline', () => {
    render(
      <SessionSelector
        sessions={[OFFLINE_SESSION, RUNNING_SESSION, HALTED_SESSION]}
        selectedId={null}
        onSelect={() => {}}
        isLoading={false}
      />
    )
    const rows = screen.getAllByRole('button')
    // First row = running, second = halted, third = offline
    expect(rows[0]).toHaveTextContent('momentum_long')
    expect(rows[1]).toHaveTextContent('absorption_fade')
    expect(rows[2]).toHaveTextContent('squeeze_breakout')
  })

  // ── NEW-4: REFUSED badge for a reconciliation-refused session ────────────

  it('shows a distinct REFUSED badge for a session with status="refused"', () => {
    render(
      <SessionSelector
        sessions={[REFUSED_SESSION]}
        selectedId={null}
        onSelect={() => {}}
        isLoading={false}
      />
    )
    const badge = screen.getByText('REFUSED')
    expect(badge).toBeInTheDocument()
    // Danger-red (#ef4444), matching the project's danger-state palette —
    // distinct from HALTED (amber) and OFFLINE (grey).
    expect(badge.style.color).toBe('rgb(239, 68, 68)')
  })

  it('sorts refused sessions near the top — after running, before halted and offline', () => {
    render(
      <SessionSelector
        sessions={[OFFLINE_SESSION, HALTED_SESSION, REFUSED_SESSION, RUNNING_SESSION]}
        selectedId={null}
        onSelect={() => {}}
        isLoading={false}
      />
    )
    const rows = screen.getAllByRole('button')
    expect(rows[0]).toHaveTextContent('momentum_long')
    expect(rows[1]).toHaveTextContent('momentum_long_mainnet')
    expect(rows[2]).toHaveTextContent('absorption_fade')
    expect(rows[3]).toHaveTextContent('squeeze_breakout')
  })
})

// ── NautilusLivePage multi-session tests ──────────────────────────────────────

vi.mock('../../hooks/useNautilusSessions', () => ({
  default: vi.fn(() => ({ sessions: [], isLoading: false })),
}))

// Stub NautilusLivePanel so page tests don't pull in WS / recharts
vi.mock('./NautilusLivePanel', () => ({
  default: ({ sessionId }) => (
    <div data-testid="panel-stub" data-session-id={sessionId ?? 'null'} />
  ),
}))

import NautilusLivePage from '../../pages/NautilusLivePage'
import useNautilusSessions from '../../hooks/useNautilusSessions'

describe('NautilusLivePage', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.mocked(useNautilusSessions).mockReturnValue({ sessions: [], isLoading: false })
  })

  it('renders without crashing', () => {
    expect(() => render(<NautilusLivePage />)).not.toThrow()
  })

  it('does NOT show SessionSelector when only one (or zero) sessions are present', () => {
    vi.mocked(useNautilusSessions).mockReturnValue({
      sessions: [RUNNING_SESSION],
      isLoading: false,
    })
    render(<NautilusLivePage />)
    // No loading/empty/rows — selector hidden when single session
    expect(screen.queryByText('RUNNING')).not.toBeInTheDocument()
  })

  it('passes the real sessionId to panel when single per-session node (not _legacy)', () => {
    // FIX 2: a single supervised node must route to the per-session REST hook,
    // not fall back to null (which would poll the legacy singleton snapshot).
    vi.mocked(useNautilusSessions).mockReturnValue({
      sessions: [RUNNING_SESSION],  // session_id: 'momentum_long_20260623'
      isLoading: false,
    })
    render(<NautilusLivePage />)
    const panel = screen.getByTestId('panel-stub')
    expect(panel.getAttribute('data-session-id')).toBe(RUNNING_SESSION.session_id)
  })

  it('passes null to panel when single session is _legacy (uses legacy WS hook)', () => {
    // A _legacy session must still route through the legacy WS path (null sessionId).
    const legacySession = {
      session_id: '_legacy',
      strategy: 'legacy',
      status: 'running',
      heartbeat_ts: Date.now(),
      fresh: true,
      capital: 1000.0,
      pnl_pct: 0.0,
      position: null,
    }
    vi.mocked(useNautilusSessions).mockReturnValue({
      sessions: [legacySession],
      isLoading: false,
    })
    render(<NautilusLivePage />)
    const panel = screen.getByTestId('panel-stub')
    expect(panel.getAttribute('data-session-id')).toBe('null')
  })

  it('passes null to panel when there are zero sessions', () => {
    vi.mocked(useNautilusSessions).mockReturnValue({ sessions: [], isLoading: false })
    render(<NautilusLivePage />)
    const panel = screen.getByTestId('panel-stub')
    expect(panel.getAttribute('data-session-id')).toBe('null')
  })

  it('shows SessionSelector when two or more sessions are present', () => {
    vi.mocked(useNautilusSessions).mockReturnValue({
      sessions: [RUNNING_SESSION, HALTED_SESSION],
      isLoading: false,
    })
    render(<NautilusLivePage />)
    // Both strategy names appear in the selector
    expect(screen.getByText('momentum_long')).toBeInTheDocument()
    expect(screen.getByText('absorption_fade')).toBeInTheDocument()
  })

  it('auto-selects the first running session when multiple sessions present', () => {
    vi.mocked(useNautilusSessions).mockReturnValue({
      sessions: [HALTED_SESSION, RUNNING_SESSION],
      isLoading: false,
    })
    render(<NautilusLivePage />)
    const panel = screen.getByTestId('panel-stub')
    // The running session should be auto-selected
    expect(panel.getAttribute('data-session-id')).toBe(RUNNING_SESSION.session_id)
  })

  it('switches the panel sessionId when a session row is clicked', async () => {
    const user = userEvent.setup()
    vi.mocked(useNautilusSessions).mockReturnValue({
      sessions: [RUNNING_SESSION, HALTED_SESSION],
      isLoading: false,
    })
    render(<NautilusLivePage />)

    // Initially auto-selected to running session
    const panel = screen.getByTestId('panel-stub')
    expect(panel.getAttribute('data-session-id')).toBe(RUNNING_SESSION.session_id)

    // Click the halted session row
    await user.click(screen.getByText('absorption_fade'))

    // Panel sessionId should now be the halted session
    expect(screen.getByTestId('panel-stub').getAttribute('data-session-id')).toBe(
      'absorption_fade_001',
    )
  })
})

// Note: NautilusLivePanel sessionId prop tests live in NautilusLivePanel.test.jsx
// where the real panel (not the stub above) can be rendered without conflict.

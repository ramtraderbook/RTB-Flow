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

  it('shows a distinct POSICIÓN ABIERTA badge and the flatten command for a dead session with a position', () => {
    const deadSession = {
      ...OFFLINE_SESSION,
      session_id: 'dead_pos_001',
      strategy: 'dead_pos_strategy',
      status: 'dead_with_position',
      possible_open_position: true,
      died_with_position: true,
      flatten_command: '.venv-nautilus/Scripts/python.exe scripts/flatten_venue.py --mainnet --flatten --confirm FLATTEN-MAINNET-BTCUSDT',
      protection_fault_count: 2,
      safety_net_count: 1,
      data_delay_entry_hold: true,
      unproved_in_a_row: 3,
      kill_switch_tripped: true,
      flatten_failure: true,
      daily_loss_used_usdt: 25,
      daily_loss_limit_usdt: 100,
    }
    render(
      <SessionSelector
        sessions={[deadSession]}
        selectedId={null}
        onSelect={() => {}}
        isLoading={false}
      />
    )
    const badge = screen.getByText('POSICIÓN ABIERTA')
    expect(badge).toBeInTheDocument()
    expect(badge.style.color).toBe('rgb(239, 68, 68)')
    expect(screen.getByTestId('dead-with-position').textContent).toBe(
      'SESIÓN MUERTA CON POSICIÓN ABIERTA POSIBLE',
    )
    expect(screen.getByTestId('flatten-command').textContent).toContain(
      '--mainnet --flatten --confirm FLATTEN-MAINNET-BTCUSDT',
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
      ...OFFLINE_SESSION,
      session_id: 'off_unconfirmed_001',
      strategy: 'off_unconfirmed_strategy',
      status: 'unconfirmed_flat',
      possible_open_position: false,
      unconfirmed_flat: true,
      flatten_command: '.venv-nautilus/Scripts/python.exe scripts/flatten_venue.py --flatten --confirm FLATTEN-BTCUSDT',
    }
    render(
      <SessionSelector
        sessions={[unconfirmed]}
        selectedId={null}
        onSelect={() => {}}
        isLoading={false}
      />
    )
    expect(screen.getByText('SIN CONFIRMAR PLANO')).toBeInTheDocument()
    expect(screen.getByTestId('unconfirmed-flat').textContent).toBe(
      'TERMINÓ SIN CONFIRMAR PLANO',
    )
    expect(screen.getByTestId('flatten-command').textContent).toContain(
      'scripts/flatten_venue.py --flatten --confirm FLATTEN-BTCUSDT',
    )
  })

  it('sorts dead-with-position sessions right after running', () => {
    const deadSession = {
      ...OFFLINE_SESSION,
      session_id: 'dead_pos_001',
      strategy: 'dead_pos_strategy',
      status: 'dead_with_position',
    }
    render(
      <SessionSelector
        sessions={[OFFLINE_SESSION, deadSession, RUNNING_SESSION, HALTED_SESSION]}
        selectedId={null}
        onSelect={() => {}}
        isLoading={false}
      />
    )
    const rows = screen.getAllByRole('button')
    expect(rows[0]).toHaveTextContent('momentum_long')
    expect(rows[1]).toHaveTextContent('dead_pos_strategy')
    expect(rows[2]).toHaveTextContent('absorption_fade')
    expect(rows[3]).toHaveTextContent('squeeze_breakout')
  })

  it('shows missing safety data as SIN DATO, never as fine', () => {
    render(
      <SessionSelector
        sessions={[RUNNING_SESSION]}
        selectedId={null}
        onSelect={() => {}}
        isLoading={false}
      />
    )
    expect(screen.getByTestId('safety-possible-open-position').textContent).toBe(
      'POSICIÓN ABIERTA POSIBLE: SIN DATO',
    )
    expect(screen.getByTestId('safety-kill-switch').textContent).toBe('KILL SWITCH: SIN DATO')
    expect(screen.getByTestId('safety-daily-loss').textContent).toBe('PÉRDIDA DIARIA: SIN DATO')
    expect(screen.queryByTestId('flatten-command')).not.toBeInTheDocument()
    expect(screen.queryByTestId('dead-with-position')).not.toBeInTheDocument()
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

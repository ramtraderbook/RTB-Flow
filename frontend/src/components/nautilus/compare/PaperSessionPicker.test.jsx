/**
 * Tests for PaperSessionPicker — paper-trade-persistence change.
 *
 * Coverage:
 * - offline sessions are now selectable alongside running sessions
 * - halted sessions remain excluded (unchanged behavior)
 * - empty-state message covers both running and offline
 * - selecting an offline session propagates its trade_history via onTradesChange
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import PaperSessionPicker from './PaperSessionPicker'
import useNautilusSessions from '../../../hooks/useNautilusSessions'
import useNautilusSessionState from '../../../hooks/useNautilusSessionState'

vi.mock('../../../hooks/useNautilusSessions', () => ({
  default: vi.fn(),
}))
vi.mock('../../../hooks/useNautilusSessionState', () => ({
  default: vi.fn(),
}))

const RUNNING_SESSION = {
  session_id: 'momentum_long_20260701_090000',
  strategy: 'momentum_long',
  status: 'running',
}

const OFFLINE_SESSION = {
  session_id: 'momentum_long_20260701_100000',
  strategy: 'momentum_long',
  status: 'offline',
}

const HALTED_SESSION = {
  session_id: 'absorption_fade_halted',
  strategy: 'absorption_fade',
  status: 'halted',
}

describe('PaperSessionPicker', () => {
  beforeEach(() => {
    vi.mocked(useNautilusSessionState).mockReturnValue({ state: null })
  })

  it('lists running and offline sessions, excludes halted', () => {
    vi.mocked(useNautilusSessions).mockReturnValue({
      sessions: [RUNNING_SESSION, OFFLINE_SESSION, HALTED_SESSION],
      isLoading: false,
    })

    render(
      <PaperSessionPicker selectedSessionId={null} onSelectId={() => {}} onTradesChange={() => {}} />,
    )

    const options = screen.getAllByRole('option')
    // 1 placeholder + running + offline (halted excluded)
    expect(options).toHaveLength(3)
    expect(options.map((o) => o.value)).toEqual(
      expect.arrayContaining([RUNNING_SESSION.session_id, OFFLINE_SESSION.session_id]),
    )
    expect(options.map((o) => o.value)).not.toContain(HALTED_SESSION.session_id)
  })

  it('shows the empty-state message covering both running and offline', () => {
    vi.mocked(useNautilusSessions).mockReturnValue({ sessions: [], isLoading: false })

    render(
      <PaperSessionPicker selectedSessionId={null} onSelectId={() => {}} onTradesChange={() => {}} />,
    )

    expect(screen.getByText(/en ejecución o detenidas/i)).toBeInTheDocument()
  })

  it('propagates trade_history when an offline session is selected', () => {
    vi.mocked(useNautilusSessions).mockReturnValue({
      sessions: [OFFLINE_SESSION],
      isLoading: false,
    })
    const trades = [{ id: 1, pnl_net: 10.0 }]
    vi.mocked(useNautilusSessionState).mockReturnValue({
      state: { status: 'offline', trade_history: trades },
    })
    const onTradesChange = vi.fn()

    render(
      <PaperSessionPicker
        selectedSessionId={OFFLINE_SESSION.session_id}
        onSelectId={() => {}}
        onTradesChange={onTradesChange}
      />,
    )

    expect(onTradesChange).toHaveBeenCalledWith(
      expect.objectContaining({ session_id: OFFLINE_SESSION.session_id }),
      trades,
    )
  })

  it('calls onSelectId when the user picks a different session', () => {
    vi.mocked(useNautilusSessions).mockReturnValue({
      sessions: [RUNNING_SESSION, OFFLINE_SESSION],
      isLoading: false,
    })
    const onSelectId = vi.fn()

    render(
      <PaperSessionPicker selectedSessionId={null} onSelectId={onSelectId} onTradesChange={() => {}} />,
    )

    fireEvent.change(screen.getByRole('combobox'), {
      target: { value: OFFLINE_SESSION.session_id },
    })

    expect(onSelectId).toHaveBeenCalledWith(OFFLINE_SESSION.session_id)
  })
})

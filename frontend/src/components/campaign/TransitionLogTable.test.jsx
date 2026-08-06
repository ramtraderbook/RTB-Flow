import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import TransitionLogTable from './TransitionLogTable'

function transition(overrides = {}) {
  return {
    id: 1,
    from_state: 'GENERATED',
    to_state: 'STATIC_VALIDATED',
    ts_ms: 1735689600000,
    actor: 'campaign.authoring',
    reason: null,
    gate_result_id: null,
    ...overrides,
  }
}

describe('TransitionLogTable', () => {
  it('renders an empty state when no candidate is selected', () => {
    render(<TransitionLogTable state={{ data: null, loading: false, error: null }} />)
    expect(screen.getByText(/no tiene transiciones registradas/)).toBeInTheDocument()
  })

  it('renders the FULL append-only log, one row per transition, in given order', () => {
    render(
      <TransitionLogTable
        state={{
          data: [
            transition({ id: 1, from_state: 'GENERATED', to_state: 'STATIC_VALIDATED' }),
            transition({ id: 2, from_state: 'STATIC_VALIDATED', to_state: 'SMOKE_PASSED', gate_result_id: 7 }),
          ],
          loading: false,
          error: null,
        }}
      />,
    )
    const rows = screen.getAllByRole('row')
    expect(rows).toHaveLength(3) // header + 2 data rows
    expect(screen.getByText('7')).toBeInTheDocument()
  })

  it('renders "—" for a null reason/gate_result_id, never the literal null', () => {
    const { container } = render(
      <TransitionLogTable state={{ data: [transition()], loading: false, error: null }} />,
    )
    expect(container.textContent).not.toMatch(/null|undefined/i)
  })

  it('renders a 503 schema-not-initialized banner distinctly', () => {
    render(
      <TransitionLogTable
        state={{ data: null, loading: false, error: { status: 503, detail: 'campaign schema not initialized' } }}
      />,
    )
    expect(screen.getByText(/Schema de campañas no inicializado/)).toBeInTheDocument()
  })

  it('Judgment Day round 2 finding B: redacts a reserved oos_from/oos_to key smuggled inside transition.reason', () => {
    render(
      <TransitionLogTable
        state={{
          data: [
            transition({
              reason: '{"detail": "mismatch", "oos_from": "2026-07-01", "oos_to": "2026-07-08"}',
            }),
          ],
          loading: false,
          error: null,
        }}
      />,
    )
    expect(screen.queryByText(/2026-07-01/)).not.toBeInTheDocument()
    expect(screen.queryByText(/2026-07-08/)).not.toBeInTheDocument()
    expect(screen.getByRole('alert')).toBeInTheDocument()
  })
})

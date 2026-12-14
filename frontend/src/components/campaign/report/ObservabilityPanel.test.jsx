import { it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import ObservabilityPanel from './ObservabilityPanel'

it('shows campaign event timeline and stalled or uncertain alerts', () => {
  render(<ObservabilityPanel data={{ events: [{ id: 1, kind: 'verdict', stage: 'replay', at_ms: 1000, payload: { verdict: 'PASS', reason: 'complete' } }], alerts: [{ run_id: 1, stage: 'wfo', status: 'stalled', reasons: ['lease_expired'], uncertainty: [] }, { run_id: 2, stage: 'replay', status: 'uncertain', reasons: [], uncertainty: ['heartbeat_policy_missing'] }] }} />)
  for (const text of ['verdict', 'PASS', 'complete', 'stalled', 'lease_expired', 'uncertain', 'heartbeat_policy_missing']) expect(screen.getByText(text)).toBeInTheDocument()
  expect(screen.getByText('01/01/1970 00:00:01 UTC')).toBeInTheDocument()
})
it('shows legacy database note, unavailable alerts and errors explicitly', () => {
  const { rerender } = render(<ObservabilityPanel data={{ events: [], alerts: null, events_table: 'absent (database predates campaign events)' }} />)
  expect(screen.getByText(/database predates campaign events/)).toBeInTheDocument()
  expect(screen.getByText(/alertas no disponibles/i)).toBeInTheDocument()
  rerender(<ObservabilityPanel error />)
  expect(screen.getByText(/error al cargar/i)).toBeInTheDocument()
})

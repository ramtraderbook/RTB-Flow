/**
 * CampaignPage error boundary — Judgment Day round 2 finding B:
 * `error.message` is a value the error boundary echoes verbatim from
 * whatever crashed (a thrown Error's `.message` can carry server-composed
 * text, e.g. a JSON parse failure that stringifies part of a response
 * body), so it must go through the same `redactReservedWindowKeys` guard
 * as every other server-provided payload in this feature.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

// The page now renders CampaignWorkspace inside the boundary; crash that child.
vi.mock('../components/campaign/CampaignWorkspace', () => ({
  default: () => {
    throw new Error('{"detail": "mismatch", "oos_from": "2026-07-01", "oos_to": "2026-07-08"}')
  },
}))

import CampaignPage from './CampaignPage'

describe('CampaignPage error boundary', () => {
  it('redacts a reserved oos_from/oos_to key smuggled inside the caught error message', () => {
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    render(<CampaignPage />)
    expect(screen.getByText(/falló al renderizar/)).toBeInTheDocument()
    expect(screen.queryByText(/2026-07-01/)).not.toBeInTheDocument()
    expect(screen.queryByText(/2026-07-08/)).not.toBeInTheDocument()
    // Both the inline warning banner AND the redaction placeholder text
    // itself mention "clave reservada de la ventana OOS" — assert on the
    // dedicated alert banner specifically, not a generic text query.
    expect(screen.getAllByRole('alert').length).toBeGreaterThan(0)
    consoleErrorSpy.mockRestore()
  })
})

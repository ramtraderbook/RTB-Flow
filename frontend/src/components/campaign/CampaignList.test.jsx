import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import CampaignList from './CampaignList'

function campaign(overrides = {}) {
  return {
    campaign_id: 'camp-1',
    created_at_ms: 1735689600000,
    symbol: 'BTCUSDT',
    is_from: '2026-01-01',
    is_to: '2026-06-30',
    status: 'ACTIVE',
    ...overrides,
  }
}

describe('CampaignList', () => {
  it('renders a loading state', () => {
    render(<CampaignList state={{ data: null, loading: true, error: null }} selectedCampaignId={null} onSelect={vi.fn()} />)
    expect(screen.getByText(/Cargando campañas/)).toBeInTheDocument()
  })

  it('renders an empty state with no campaigns', () => {
    render(<CampaignList state={{ data: [], loading: false, error: null }} selectedCampaignId={null} onSelect={vi.fn()} />)
    expect(screen.getByText(/No hay campañas registradas/)).toBeInTheDocument()
  })

  it('renders each campaign row and never renders the OOS reserved window (only is_from/is_to)', () => {
    render(
      <CampaignList
        state={{ data: [campaign()], loading: false, error: null }}
        selectedCampaignId={null}
        onSelect={vi.fn()}
      />,
    )
    expect(screen.getByText('camp-1')).toBeInTheDocument()
    expect(screen.getByText(/2026-01-01/)).toBeInTheDocument()
    expect(screen.getByText(/2026-06-30/)).toBeInTheDocument()
  })

  // Judgment Day finding G: the test above proves nothing about OOS
  // leakage — it feeds a payload with NO OOS data at all, so it would pass
  // identically even if the component rendered OOS fields verbatim. This
  // one smuggles real `oos_from`/`oos_to` values (a backend regression
  // could add these to the `Campaign` payload even though the typed shape
  // doesn't declare them) and asserts they never render, mirroring the
  // pattern already used correctly in `RunReportPanel.test.jsx` /
  // `StatusReportPanel.test.jsx`.
  it('never renders oos_from/oos_to even if a backend regression adds them to the campaign payload', () => {
    render(
      <CampaignList
        state={{
          data: [campaign({ oos_from: '2026-07-01', oos_to: '2026-07-08' })],
          loading: false,
          error: null,
        }}
        selectedCampaignId={null}
        onSelect={vi.fn()}
      />,
    )
    expect(screen.getByText('camp-1')).toBeInTheDocument()
    expect(screen.queryByText(/2026-07-01/)).not.toBeInTheDocument()
    expect(screen.queryByText(/2026-07-08/)).not.toBeInTheDocument()
  })

  it('clicking a row calls onSelect with its campaign_id', async () => {
    const onSelect = vi.fn()
    render(
      <CampaignList
        state={{ data: [campaign()], loading: false, error: null }}
        selectedCampaignId={null}
        onSelect={onSelect}
      />,
    )
    await userEvent.click(screen.getByRole('option', { name: /camp-1/ }))
    expect(onSelect).toHaveBeenCalledWith('camp-1')
  })

  it('renders a 404 error banner distinctly', () => {
    render(
      <CampaignList
        state={{ data: null, loading: false, error: { status: 404, detail: 'not found' } }}
        selectedCampaignId={null}
        onSelect={vi.fn()}
      />,
    )
    expect(screen.getByText(/No encontrado \(404\)/)).toBeInTheDocument()
  })
})

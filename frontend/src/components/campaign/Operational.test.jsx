import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import CampaignTokenInput from './CampaignTokenInput'
import FunnelComparison from './FunnelComparison'
import DetailsBlock from './DetailsBlock'

describe('operational console', () => {
  it('masks the token', () => {
    render(<CampaignTokenInput value="secret" onChange={vi.fn()} />)
    expect(screen.getByLabelText(/token/i)).toHaveAttribute('type', 'password')
  })
  it('orders funnel by position and shows activity without financial metrics', () => {
    render(<FunnelComparison funnel={{funnel: null, members: [{position: 2, candidate_id: 'b', activity_trades: 1234}, {position: 1, candidate_id: 'a', activity_trades: 3}], attempts: [], discards: []}} runs={[]} />)
    const rows = screen.getAllByRole('row')
    expect(rows[1]).toHaveTextContent('a')
    expect(rows[2]).toHaveTextContent('1.234')
    expect(screen.queryByText(/pnl|win rate/i)).not.toBeInTheDocument()
  })
  it('formats nested numbers and keeps raw json collapsible', () => {
    render(<DetailsBlock details={{nested: {amount: 1234.56}}} />)
    expect(screen.getByText('1.234,56')).toBeInTheDocument()
    expect(screen.getByText(/JSON/).closest('details')).not.toHaveAttribute('open')
  })
})

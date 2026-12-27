import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import TradesDetailTable from './TradesDetailTable'

const COLUMNS = [
  { key: 'id', label: '#', sortable: false, width: 40, align: 'center' },
  { key: 'side', label: 'Lado', sortable: false, width: 80, align: 'left' },
]

const TRADES = [{ id: 1, side: 'Largo' }]

function renderCell(col: any, trade: any) {
  return <span>{col.key === 'id' ? trade.id : trade.side}</span>
}

describe('TradesDetailTable optional spreadWidth', () => {
  it('keeps fixed pixel columns by default for existing users', () => {
    render(
      <TradesDetailTable
        trades={TRADES}
        columns={COLUMNS}
        renderCell={renderCell}
        virtualized={false}
        showToolbar={false}
        showFooter={false}
      />,
    )
    const header = screen.getByText('#').parentElement as HTMLElement
    expect(header.style.gridTemplateColumns).toBe('40px 80px')
  })

  it('spreads the columns over the available width when requested', () => {
    render(
      <TradesDetailTable
        trades={TRADES}
        columns={COLUMNS}
        renderCell={renderCell}
        virtualized={false}
        showToolbar={false}
        showFooter={false}
        spreadWidth
      />,
    )
    const header = screen.getByText('#').parentElement as HTMLElement
    expect(header.style.gridTemplateColumns).toContain('minmax(40px, 1fr)')
    expect(header.style.gridTemplateColumns).toContain('minmax(80px, 1fr)')
    // Row cells use the same spread grid.
    const row = screen.getByText('Largo').parentElement?.parentElement as HTMLElement
    expect(row.style.gridTemplateColumns).toContain('minmax(40px, 1fr)')
  })
})

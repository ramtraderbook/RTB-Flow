import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import MakerExecutionPanel from './MakerExecutionPanel'

const counts = { maker_fill_count: 1234, taker_fill_count: 12, maker_fees: 1234.125, taker_fees: 0.0007 }

describe('MakerExecutionPanel', () => {
  it('reports the entry lifecycle and liquidity totals and fees for every leg', () => {
    render(<MakerExecutionPanel
      rule="touch"
      entry={{ submitted: 80, filled: 71, partially_filled: 7, cancelled_on_timeout: 8,
        post_only_rejected: 1, invalid_stop_rejected: 2, invalid_price_rejected: 3 }}
      execution={{ ...counts, by_leg: { entry: counts, tp: counts, sl: counts, other_exit: counts } }}
    />)
    expect(screen.getByText('Toque (optimista)')).toBeInTheDocument()
    for (const [label, value] of [
      ['Enviadas', '80'], ['Con fill', '71'], ['Con fill parcial', '7'], ['Canceladas por timeout', '8'],
      ['Rechazos post-only', '1'], ['Stop inválido', '2'], ['Precio inválido', '3'],
    ]) {
      expect(screen.getByText(label).nextElementSibling).toHaveTextContent(value)
    }
    const table = within(screen.getByRole('table', { name: 'Fills y comisiones por pata' }))
    for (const leg of ['Total', 'Entrada', 'TP', 'SL', 'Otras salidas']) {
      const row = table.getByRole('row', { name: new RegExp(`^${leg} `) })
      expect(within(row).getAllByRole('cell').map(cell => cell.textContent))
        .toEqual(['1.234', '12', '1.234,1250', '0,0007'])
    }
  })

  it('shows TP-only metrics without inventing entry counters or an applied rule', () => {
    render(<MakerExecutionPanel execution={{ ...counts, tp_post_only_fallbacks: 0 }} />)
    expect(screen.getByRole('region', { name: 'Ejecución maker' })).toBeInTheDocument()
    expect(screen.queryByText('Enviadas')).not.toBeInTheDocument()
    expect(screen.queryByText('Regla aplicada')).not.toBeInTheDocument()
    expect(screen.getByText('Reenvíos de TP tras rechazo post-only').nextElementSibling).toHaveTextContent('0')
  })
})

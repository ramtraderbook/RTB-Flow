import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'
import LiquidationsEnhanced from './LiquidationsEnhanced'
import useStore from '../hooks/useStore'

afterEach(cleanup)

it('retains liquidation direction colors and uses the zebra token', () => {
  useStore.setState({ indicators: { orderflow: {} } })
  render(<LiquidationsEnhanced />)
  const row = screen.getByText('15m').closest('.rounded.p-3')
  expect(row.style.backgroundColor).toBe('var(--color-row-alt)')
  expect(within(row).getByText('Longs').nextElementSibling.style.color).toBe('rgb(239, 68, 68)')
})
it('keeps negative badge labels red on readable inset backgrounds and preserves positive labels', () => {
  useStore.setState({ indicators: { orderflow: {
    liq_readiness_5m: 'mature', liq_dominant_5m: 'LONGS', liq_signal_5m: 'LONG_SQUEEZE',
    liq_context_5m: 'EXHAUSTION', liq_severity_5m: 'EXTREME',
    liq_readiness_15m: 'mature', liq_dominant_15m: 'SHORTS',
    liq_cascade_active: true, liq_cascade_direction: 'DOWN', liq_cascade_count: 2, liq_cascade_volume: 1,
  } } })
  render(<LiquidationsEnhanced />)
  for (const label of ['LONGS', 'LONG_SQUEEZE', 'EXHAUSTION', 'EXTREME', 'CASCADE DOWN', 'DOWN']) {
    const badge = screen.getByText(label)
    expect(badge.style.color).toBe('rgb(239, 68, 68)')
    expect(badge.style.backgroundColor).toBe('rgb(8, 12, 29)')
  }
  expect(screen.getByText('CASCADE').style.color).toBe('rgb(239, 68, 68)')
  expect(screen.getByText('CASCADE').style.backgroundColor).toBe('rgb(8, 12, 29)')
  expect(screen.getByText('SHORTS').style.color).toBe('rgb(34, 197, 94)')
})


import { it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import WfoPolicyPanel from './WfoPolicyPanel'

it('shows sealed policy provenance and timeframe color', () => {
  render(<WfoPolicyPanel policy={{ version: 'btc-wfo-tf-v1', timeframe: '5m', mode: 'rolling', n_folds: 3, is_days: 10, oos_days: 5, purge: 1, embargo: 1, usable_from: '2020-01-01', usable_to: '2020-01-31', fallback: true, reason: 'insufficient validated IS coverage', override_reason: 'operator geometry', seal_sha256: 'a'.repeat(64) }} />)
  expect(screen.getByText('btc-wfo-tf-v1')).toBeInTheDocument()
  expect(screen.getByText('5m')).toHaveStyle({ color: '#34d399' })
  expect(screen.getByText(/insufficient validated IS coverage/)).toBeInTheDocument()
  expect(screen.getByText(/operator geometry/)).toBeInTheDocument()
  expect(screen.getByText('aaaaaaaaaaaa')).toBeInTheDocument()
})

it('distinguishes legacy unsealed and unavailable policy', () => {
  const { rerender } = render(<WfoPolicyPanel policy={{ status: 'unsealed_legacy' }} />)
  expect(screen.getByText(/legacy unsealed/i)).toBeInTheDocument()
  rerender(<WfoPolicyPanel />)
  expect(screen.getByText(/no disponible/i)).toBeInTheDocument()
})

import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import DepthAlertsPanel from './DepthAlertsPanel'
import useStore from '../hooks/useStore'

afterEach(cleanup)

it('retains the depth alert identity while using chrome for time and separators', () => {
  useStore.setState({ depthAlerts: [{ type: 'SAT_ON_OFFER', timestamp: 1 }] })
  render(<DepthAlertsPanel />)
  const alert = screen.getByText('SAT_ON_OFFER')
  expect(alert.parentElement.style.color).toBe('rgb(239, 68, 68)')
  expect(alert.parentElement.parentElement.style.borderBottom).toContain('var(--color-border-row)')
  expect(alert.parentElement.parentElement.firstChild.style.color).toBe('var(--color-text-muted)')
})

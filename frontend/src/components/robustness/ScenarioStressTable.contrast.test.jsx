import { it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import ScenarioStressTable from './ScenarioStressTable'

it('keeps failure text semantic red without a marker on striped rows', () => {
  render(<ScenarioStressTable report={{ scenarios: [{ name: 'one', passed: true }, { name: 'two', passed: false }] }} />)
  const failure = screen.getByText('FALLA')
  expect(failure).toHaveStyle({ color: '#ef4444' })
  expect(failure.textContent).toBe('FALLA')
  expect(failure.querySelector('[aria-hidden="true"]')).toBeNull()
})

import { it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import ScenarioStressTable from './ScenarioStressTable'

it('keeps failure text readable with a red marker on striped rows', () => {
  render(<ScenarioStressTable report={{ scenarios: [{ name: 'one', passed: true }, { name: 'two', passed: false }] }} />)
  const failure = screen.getByText('FALLA')
  expect(failure).toHaveStyle({ color: 'var(--color-text)' })
  expect(failure.querySelector('[aria-hidden="true"]')).toHaveStyle({ color: '#ef4444' })
})

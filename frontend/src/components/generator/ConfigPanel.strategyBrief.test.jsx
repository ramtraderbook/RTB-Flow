import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import ConfigPanel from './ConfigPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'


function mockFetch() {
  return vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) }))
}


describe('ConfigPanel strategy brief', () => {
  const initialState = useGeneratorStore.getState()

  beforeEach(() => {
    global.fetch = mockFetch()
  })

  afterEach(() => {
    vi.restoreAllMocks()
    useGeneratorStore.setState(initialState, true)
  })

  it('renders a required bounded natural-language input and stores operator text', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))

    const input = screen.getByLabelText('STRATEGY BRIEF')
    expect(input).toHaveAttribute('required')
    expect(input).toHaveAttribute('maxlength', '4000')

    fireEvent.change(input, { target: { value: 'Scalp a CVD continuation after absorption.' } })
    expect(useGeneratorStore.getState().config.llm.strategy_brief).toBe(
      'Scalp a CVD continuation after absorption.',
    )
  })

  it('keeps LLM launch disabled until the brief contains non-whitespace text', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))
    const launch = screen.getByRole('button', { name: '▶ INICIAR LLM' })
    const input = screen.getByLabelText('STRATEGY BRIEF')

    expect(launch).toBeDisabled()
    fireEvent.change(input, { target: { value: '   ' } })
    expect(launch).toBeDisabled()
    fireEvent.change(input, { target: { value: 'Trade a momentum pullback.' } })
    expect(launch).toBeEnabled()
  })
})

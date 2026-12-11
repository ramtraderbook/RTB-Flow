/**
 * ConfigPanel — Módulo 3.3 "Técnicos" (technical) is a selectable LLM module.
 *
 * Regression lock for change: module-33-technical-audit-hardening.
 * The LLM Generator web UI must offer the technical module (RSI/MACD/ATR…)
 * alongside orderflow/general/depth, and selecting it must place 'technical'
 * into the emitted llm.indicator_filters.modules payload.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

function _mockFetch() {
  return vi.fn(async () => ({
    ok: true,
    status: 200,
    json: async () => ({}),
  }))
}

describe('ConfigPanel — technical module option (LLM tab)', () => {
  const initialState = useGeneratorStore.getState()

  beforeEach(() => {
    global.fetch = _mockFetch()
  })

  afterEach(() => {
    vi.restoreAllMocks()
    useGeneratorStore.setState(initialState, true)
  })

  it('renders the Técnicos module option in the LLM tab', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))
    expect(screen.getByText(/Técnicos/)).toBeInTheDocument()
  })

  it('selecting Técnicos adds "technical" to the emitted modules payload', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))

    const option = screen.getByText(/Técnicos/)
    const checkbox = option.closest('label').querySelector('input[type="checkbox"]')
    expect(checkbox.checked).toBe(true)
    fireEvent.click(checkbox)
    expect(checkbox.checked).toBe(false)
    expect(useGeneratorStore.getState().config.llm.indicator_filters.modules).not.toContain('technical')

    fireEvent.click(checkbox)

    const modules = useGeneratorStore.getState().config.llm.indicator_filters.modules
    expect(modules).toContain('technical')
  })
})

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import ConfigPanel from './ConfigPanel'
import { DEFAULT_CONFIG, buildLLMRunBody, useGeneratorStore } from '../../hooks/useGenerator'

describe('LLM generator defaults', () => {
  const initialState = useGeneratorStore.getState()

  beforeEach(() => {
    global.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) }))
  })

  afterEach(() => {
    vi.restoreAllMocks()
    useGeneratorStore.setState(initialState, true)
  })

  it('starts on DeepSeek V4.1 Flash through OpenCode Zen (owner decision 2026-11-18)', () => {
    expect(DEFAULT_CONFIG.llm.provider).toBe('opencode_zen')
    expect(DEFAULT_CONFIG.llm.model).toBe('deepseek-v4.1-flash')
    const designer = buildLLMRunBody(DEFAULT_CONFIG).designer
    expect(designer.provider).toBe('opencode_zen')
    expect(designer.model).toBe('deepseek-v4.1-flash')
  })

  it('sizes fixed-USD entries at 250 so Replay can clear the venue minimum', () => {
    expect(DEFAULT_CONFIG.llm.sizing_params.fixed_usd_amount).toBe(250)
    expect(DEFAULT_CONFIG.combinator.fixed_usd_amount).toBe(250)
    expect(buildLLMRunBody(DEFAULT_CONFIG).run_config.sizing_params.fixed_usd_amount).toBe(250)
  })

  it('only keeps the filters the operator turned on: WR, average PnL and payout start off', () => {
    const targets = DEFAULT_CONFIG.llm.fitness_targets
    expect(targets.min_win_rate).toBe(0)
    expect(targets.min_avg_pnl).toBe(0)
    expect(targets.min_avg_pnl_enabled).toBe(false)
    expect(buildLLMRunBody(DEFAULT_CONFIG).run_config.fitness_targets.min_avg_pnl_enabled).toBe(false)
    expect(targets.min_payout).toBe(0)
    // Stagnation off too: one equity point per closed trade makes it far stricter than it reads.
    expect(targets.max_stagnation).toBe(100)
    expect(DEFAULT_CONFIG.max_stagnation_pct).toBe(100)
    // The ones that stay on by default.
    expect(targets.min_pf).toBe(1.0)
    expect(targets.max_dd).toBe(25.0)
    expect(targets.min_trades).toBe(10)
    // AUTO mode: same policy for win rate.
    expect(DEFAULT_CONFIG.min_win_rate).toBe(0)
    expect(DEFAULT_CONFIG.min_avg_trade_pnl).toBe(0)
  })

  it('shows 0 in the inputs of the filters that are off', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))
    for (const label of ['MIN WR %', 'MIN AVG PNL $', 'MIN PAYOUT']) {
      const input = screen.getByText(label).parentElement.querySelector('input[type="number"]')
      expect(input.value).toBe('0')
    }
  })

  it('requires an explicit action to enable the average PnL filter', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))
    const toggle = screen.getByRole('checkbox', { name: 'Activar filtro de PnL promedio' })
    const input = screen.getByText('MIN AVG PNL $').parentElement.querySelector('input[type="number"]')
    expect(toggle).not.toBeChecked()
    expect(input).toBeDisabled()
    fireEvent.click(toggle)
    expect(input).toBeEnabled()
    expect(buildLLMRunBody(useGeneratorStore.getState().config).run_config.fitness_targets.min_avg_pnl_enabled).toBe(true)
  })

  it('keeps Depth in AUTO but explains its exclusion from LLM Cribado', () => {
    render(<ConfigPanel />)
    expect(screen.getByRole('checkbox', { name: /Depth/ })).toBeEnabled()
    fireEvent.click(screen.getByText('LLM'))
    expect(screen.queryByRole('checkbox', { name: /^Depth$/ })).not.toBeInTheDocument()
    expect(screen.getByText(/Depth.*Cribado/)).toBeInTheDocument()
  })

  it('offers no Anthropic option in the provider fallback when the provider list is empty', () => {
    useGeneratorStore.setState({ llmProviders: [], llmLoadingProviders: false, loadLLMProviders: vi.fn() })
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))
    const values = Array.from(document.querySelectorAll('option')).map((o) => o.value)
    expect(values).not.toContain('anthropic')
    expect(values).toContain('opencode_zen')
    expect(values).toContain('openai')
  })

  it('never requests a dry run from the web', () => {
    expect(buildLLMRunBody(DEFAULT_CONFIG).designer.dry_run).toBe(false)
  })

  it('does not show a Dry Run control that does nothing', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))
    expect(screen.queryByText(/DRY RUN/i)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Lanzar búsqueda$/ })).toBeInTheDocument()
  })
})

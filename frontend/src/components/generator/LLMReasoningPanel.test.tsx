import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import LLMReasoningPanel from './LLMReasoningPanel'

describe('hypothesis card', () => {
  it('renders all card fields and fingerprint as plain text', () => {
    const card = {
      title: '<img src=x onerror=alert(1)>', mechanism: 'causal mechanism', market_condition: 'market condition',
      expected_behavior: 'expected behavior', falsification_condition: 'falsification condition',
      direction: 'LONG', horizon: 'scalping', archetype: 'momentum_continuation',
      indicator_requirements: ['delta', 'cvd'], novelty_rationale: 'novelty rationale', risks: ['risk one', 'risk two'],
    }
    const { container } = render(<LLMReasoningPanel iteration={{ hypothesis_card: { schema_version: 1, card, fingerprint: 'abc123' } }} />)
    expect(screen.getByText('Hipótesis')).toBeInTheDocument()
    for (const value of [card.title, card.mechanism, card.market_condition, card.expected_behavior,
      card.falsification_condition, card.direction, card.horizon, card.archetype, 'delta', 'cvd',
      card.novelty_rationale, 'risk one', 'risk two', 'abc123']) {
      expect(screen.getByText(value)).toBeInTheDocument()
    }
    expect(container.querySelector('img')).toBeNull()
    expect(screen.queryByText('Sin ficha de hipótesis (planner desactivado o run histórico)')).not.toBeInTheDocument()
  })

  it('explains an unavailable hypothesis card on demand', () => {
    render(<LLMReasoningPanel iteration={{ hypothesis_card: {} }} />)
    const full = 'Sin ficha de hipótesis (planner desactivado o run histórico)'
    expect(screen.queryByText(full)).not.toBeInTheDocument()
    expect(screen.getByText('Sin ficha de hipótesis')).toBeVisible()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Ficha de hipótesis' }))
    expect(screen.getByRole('tooltip')).toHaveTextContent(full)
  })

  it('exposes the screening caveat on demand', () => {
    render(<LLMReasoningPanel screeningDetail iteration={{}} />)
    const full = 'Cribado es aproximado y no constituye aprobación financiera.'
    expect(screen.queryByText(full)).not.toBeInTheDocument()
    expect(screen.getByText('Cribado aprox. · no es aprobación financiera.')).toBeVisible()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Cribado aproximado' }))
    expect(screen.getByRole('tooltip')).toHaveTextContent(full)
  })

  it('hides the section for historical or disabled planner cards', () => {
    render(<LLMReasoningPanel iteration={{ hypothesis_card: null }} />)
    expect(screen.queryByText('Hipótesis')).not.toBeInTheDocument()
    expect(screen.queryByText('Sin ficha de hipótesis (planner desactivado o run histórico)')).not.toBeInTheDocument()
  })
})

describe('critic issues', () => {
  it('renders critic issues as plain text with a non-approval title', () => {
    const issues = [{ code: 'incompatible_conditions', severity: 'error', evidence: '<b>x</b> ranges', suggestion: 'Review ranges.' }]
    const { container } = render(<LLMReasoningPanel iteration={{ critic_issues: issues }} />)
    expect(screen.getByText('Crítico causal (no es aprobación)')).toBeInTheDocument()
    expect(screen.getByText('error · incompatible_conditions')).toBeInTheDocument()
    expect(screen.getByText('<b>x</b> ranges')).toBeInTheDocument()
    expect(container.querySelector('b')).toBeNull()
  })

  it.each([
    ['verified', 'Findings sobre el YAML guardado (bytes verificados)'],
    ['mismatch', 'El YAML guardado difiere del inspeccionado: findings sólo diagnósticos'],
    ['unavailable', 'Binding del YAML no disponible: findings sólo diagnósticos'],
  ])('shows the %s YAML binding of the critic findings', (status, label) => {
    render(<LLMReasoningPanel iteration={{ critic_issues: [], critic_yaml_binding: { status } }} />)
    expect(screen.getByText(label)).toBeInTheDocument()
  })

  it('omits the binding line for old rows without binding', () => {
    render(<LLMReasoningPanel iteration={{ critic_issues: [] }} />)
    expect(screen.queryByText(/findings sólo diagnósticos|bytes verificados/)).not.toBeInTheDocument()
  })

  it('hides the section when the critic did not run', () => {
    render(<LLMReasoningPanel iteration={{}} />)
    expect(screen.queryByText('Crítico causal (no es aprobación)')).not.toBeInTheDocument()
  })

  it('marks advisory LLM critic findings', () => {
    render(<LLMReasoningPanel iteration={{ critic_issues: [
      { code: 'lookahead_wording', severity: 'warning', evidence: 'e', suggestion: 's', source: 'llm' },
      { code: 'mechanism_restatement', severity: 'warning', evidence: 'd', suggestion: 's' },
    ] }} />)
    expect(screen.getByText(/lookahead_wording · LLM \(consultivo\)/)).toBeInTheDocument()
    expect(screen.queryByText(/mechanism_restatement · LLM/)).toBeNull()
  })
})

import { afterEach, describe, expect, it } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'

import { LLMLaunchPreflight } from './LaunchReadiness'
import { useGeneratorStore } from '../../hooks/useGenerator'

describe('LLM preflight effective targets', () => {
  const initialState = useGeneratorStore.getState()

  afterEach(() => useGeneratorStore.setState(initialState, true))

  it('shows the effective approximate prefilter thresholds', () => {
    useGeneratorStore.setState({ llmPreflight: { ready: true, effective_fitness_targets: {
      min_pf: 1, max_dd: 15, min_trades: 10, min_win_rate: 40, max_consec_loss: 15,
      min_avg_pnl: 0, min_avg_pnl_enabled: false, max_stagnation: 30, min_payout: 0,
    } } })
    render(<LLMLaunchPreflight />)
    const block = screen.getByRole('group', { name: 'Prefiltro financiero efectivo' })
    expect(within(block).getByText('Profit Factor mínimo').nextElementSibling).toHaveTextContent('1')
    expect(within(block).queryByText(/PF Cribado ≥/)).not.toBeInTheDocument()
    expect(within(block).getByText('Win Rate mínimo %').nextElementSibling).toHaveTextContent('40')
    expect(within(block).getByText('Estancamiento máximo %').nextElementSibling).toHaveTextContent('30')
    expect(within(block).getByText('PnL promedio por trade').nextElementSibling).toHaveTextContent('desactivado')
    const fullText = 'Prefiltro financiero efectivo (métricas aproximadas de Cribado, no aprueba). Solo descarta candidatas; la aprobación sale de un fresh Replay Nautilus.'
    expect(screen.queryByText(fullText)).not.toBeInTheDocument()
    fireEvent.focus(within(block).getByRole('button', { name: 'Ayuda: Prefiltro financiero efectivo' }))
    expect(screen.getByText(/métricas aproximadas de Cribado, no aprueba/)).toBeInTheDocument()
    expect(screen.getByRole('tooltip')).toHaveTextContent(fullText)
  })

  it('shows the checked experimental floor separately from the Replay target', () => {
    useGeneratorStore.setState({ config: { ...initialState.config, screening_gates: {
      ...initialState.config.screening_gates, prefilter_min_pf: 0.6 } },
    llmPreflight: { ready: true, prefilter_min_pf: 0.85, effective_fitness_targets: { min_pf: 1 } } })
    render(<LLMLaunchPreflight />)
    const block = screen.getByRole('group', { name: 'Prefiltro financiero efectivo' })
    expect(within(block).getByText(/PF Cribado ≥ 0,85 \(experimento\); aprobación Replay PF ≥ 1/)).toBeInTheDocument()
    expect(within(block).queryByText('Profit Factor mínimo')).not.toBeInTheDocument()
  })

  it('formats thresholds and budget with the shared Latin grouping and four-digit precision', () => {
    useGeneratorStore.setState({ llmPreflight: { ready: true, cost: { max_budget_usd: 1234.5678 }, effective_fitness_targets: { min_pf: 1234.5678 } } })
    render(<LLMLaunchPreflight />)
    expect(screen.getByText('Profit Factor mínimo').nextElementSibling).toHaveTextContent('1.234,5678')
    expect(screen.getByText(/Presupuesto configurado/)).toHaveTextContent('$1.234,5678')
  })

  it('distinguishes admissible small PF floors and enabled average PnL from zero', () => {
    useGeneratorStore.setState({ llmPreflight: { ready: true, prefilter_min_pf: 0.00001,
      effective_fitness_targets: { min_pf: 0.00002, min_avg_pnl: 0.00001, min_avg_pnl_enabled: true } } })
    const { rerender } = render(<LLMLaunchPreflight />)
    expect(screen.getByText('PF Cribado ≥ 0,00001 (experimento); aprobación Replay PF ≥ 0,00002')).toBeInTheDocument()
    expect(screen.getByText('PnL promedio por trade').nextElementSibling).toHaveTextContent(/^0,00001$/)
    act(() => useGeneratorStore.setState({ llmPreflight: { ready: true, effective_fitness_targets: { min_pf: 0, min_avg_pnl: 0 } } }))
    rerender(<LLMLaunchPreflight />)
    expect(screen.getByText('Profit Factor mínimo').nextElementSibling).toHaveTextContent(/^0$/)
    expect(screen.getByText('PnL promedio por trade').nextElementSibling).toHaveTextContent(/^0$/)
    expect(screen.getByText('Payout mínimo').nextElementSibling).toHaveTextContent(/^—$/)
  })

  it('preserves exponential-notation thresholds without binary float artifacts', () => {
    useGeneratorStore.setState({ llmPreflight: { ready: true, prefilter_min_pf: 1e-7,
      effective_fitness_targets: { min_pf: 0.3, min_avg_pnl: -1e-7 } } })
    render(<LLMLaunchPreflight />)
    expect(screen.getByText('PF Cribado ≥ 0,0000001 (experimento); aprobación Replay PF ≥ 0,3')).toBeInTheDocument()
    expect(screen.getByText('PnL promedio por trade').nextElementSibling).toHaveTextContent(/^-0,0000001$/)
  })

  it('keeps older preflight reports compatible', () => {
    useGeneratorStore.setState({ llmPreflight: { ready: true } })
    render(<LLMLaunchPreflight />)
    expect(screen.getByText(/requisitos disponibles/)).toBeInTheDocument()
    expect(screen.queryByRole('group', { name: 'Prefiltro financiero efectivo' })).not.toBeInTheDocument()
  })
})

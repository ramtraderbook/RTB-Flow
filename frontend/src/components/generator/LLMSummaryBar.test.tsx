import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import LLMSummaryBar from './LLMSummaryBar'

describe('LLMSummaryBar', () => {
  it('describes target as screening candidates', () => {
    render(<LLMSummaryBar runStatus={{ status: 'completed', stop_reason: 'target_reached' }} iterations={[]} />)
    expect(screen.getByText(/Candidatas de Cribado alcanzadas/)).toBeInTheDocument()
  })
  it('explains a refused budget reservation', () => {
    render(<LLMSummaryBar runStatus={{ status: 'stopped', stop_reason: 'budget_reservation_exhausted' }} iterations={[]} />)
    expect(screen.getByText(/Presupuesto insuficiente para la próxima llamada/)).toBeInTheDocument()
    expect(screen.getByText(/reserva máxima de la próxima llamada/)).toBeInTheDocument()
  })
  it('counts duplicates separately rather than as failures', () => {
    render(<LLMSummaryBar runStatus={{ max_iterations: 4 }} iterations={[{ outcome: 'pass' }, { outcome: 'duplicate' }, { outcome: 'fail_fitness' }, { outcome: 'skipped' }]} />)
    expect(within(screen.getByText('FAIL').parentElement!).getByText('1')).toBeInTheDocument()
    expect(within(screen.getByText('duplicadas').parentElement!).getByText('1')).toBeInTheDocument()
  })

  it('does not invent zero from missing or partial unpriced iteration costs', () => {
    const { rerender } = render(<LLMSummaryBar runStatus={{ status: 'completed', stop_reason: 'max_iterations' }} iterations={[]} />)
    expect(screen.getByTitle('sin iteraciones con costo')).toHaveTextContent('—')
    expect(screen.getByText(/Completado/)).toBeInTheDocument()
    expect(screen.queryByText(/\$0/)).not.toBeInTheDocument()

    rerender(<LLMSummaryBar runStatus={{ max_iterations: 2 }} iterations={[{ outcome: 'pass', cost_usd: 0 }, { outcome: 'fail_fitness' }]} />)
    expect(screen.getByTitle('costo incompleto: hay iteraciones sin precio')).toHaveTextContent('—')
    expect(screen.queryByText(/\$0/)).not.toBeInTheDocument()

    rerender(<LLMSummaryBar runStatus={{}} iterations={[{ outcome: 'pass', cost_usd: 0.5 }, { outcome: 'fail_fitness', cost_usd: null }]} />)
    expect(screen.getByTitle('costo incompleto: hay iteraciones sin precio')).toHaveTextContent('—')
    expect(screen.queryByText('$0,500')).not.toBeInTheDocument()

    rerender(<LLMSummaryBar runStatus={{}} iterations={[{ outcome: 'pass', cost_usd: 0.25, unpriced_repair_timeouts: 1 }]} />)
    expect(screen.getByTitle('costo incompleto: hay iteraciones sin precio')).toHaveTextContent('—')

    rerender(<LLMSummaryBar runStatus={{}} iterations={[{ outcome: 'pass', cost_usd: 0.25, llm_audit_json: '{"unpriced_repair_timeouts":1}' }]} />)
    expect(screen.getByTitle('costo incompleto: hay iteraciones sin precio')).toHaveTextContent('—')
  })

  it('preserves a real zero and formats a complete cost with three USD decimals', () => {
    const { rerender } = render(<LLMSummaryBar runStatus={{ max_iterations: 2 }} iterations={[{ outcome: 'pass', cost_usd: 0 }, { outcome: 'skipped', cost_usd: 0 }]} />)
    const zero = screen.getByText('$0,000')
    expect(zero).toBeInTheDocument()
    expect(zero).toHaveStyle({ fontVariantNumeric: 'tabular-nums' })
    expect(screen.queryByTitle('costo incompleto: hay iteraciones sin precio')).not.toBeInTheDocument()
    expect(within(screen.getByText('FAIL').parentElement!).getByText('0')).toBeInTheDocument()

    rerender(<LLMSummaryBar runStatus={{}} iterations={[{ cost_usd: 0.125 }, { cost_usd: 0.25 }]} />)
    expect(screen.getByText('$0,375')).toBeInTheDocument()
    expect(screen.getByText('Cost')).toHaveStyle({ color: '#94a3b8' })
  })
})

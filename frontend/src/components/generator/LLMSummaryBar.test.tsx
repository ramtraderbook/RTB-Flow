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
  it('explains repeated abstention and retains the displayed cost', () => {
    render(<LLMSummaryBar runStatus={{ status: 'completed', stop_reason: 'repeated_abstention' }} iterations={[{ outcome: 'abstention', cost_usd: 1.25 }]} />)
    expect(screen.getByText(/Detenida por abstenciones repetidas del modelo/)).toBeVisible()
    expect(screen.getByText(/El modelo respondió sin una estrategia dos veces seguidas\. El costo ya incurrido se mantiene\./)).toBeVisible()
    expect(screen.getByText('$1,250')).toBeVisible()
  })
  it('shows an unknown terminal reason instead of omitting it', () => {
    render(<LLMSummaryBar runStatus={{ status: 'stopped', stop_reason: 'future_reason' }} iterations={[]} />)
    expect(screen.getByText(/future_reason/)).toBeVisible()
  })
  it('counts duplicates separately rather than as failures', () => {
    render(<LLMSummaryBar runStatus={{ max_iterations: 4 }} iterations={[{ outcome: 'pass' }, { outcome: 'duplicate' }, { outcome: 'fail_fitness' }, { outcome: 'skipped' }]} />)
    expect(within(screen.getByText('FAIL').parentElement!).getByText('1')).toBeInTheDocument()
    expect(within(screen.getByText('duplicadas').parentElement!).getByText('1')).toBeInTheDocument()
  })
})

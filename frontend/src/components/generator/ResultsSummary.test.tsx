import { describe, it, expect } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import ResultsSummary from './results/ResultsSummary'

describe('results summary', () => {
  it('shows milestone outcome and sourced metadata', () => {
    render(<ResultsSummary mode="milestone" status="completed" run={{ state: 'VALIDATED', provider: 'zen', model: 'modelo', max_iterations: 40, total_cost_usd: 1.82, shortlist: [{}, {}], candidate: { strategy_id: 1 }, design_window: { date_from: '2026-09-02', date_to: '2026-10-05' }, holdout_window: { date_from: '2026-10-06', date_to: '2026-10-12' }, terminal_reason: 'validada' }} funnel={{ attempts: 24, candidates: 4 }} />)
    const summary = within(screen.getByRole('region', { name: 'Resumen de la corrida' }))
    expect(summary.getByText('Una candidata validada en Replay')).toBeInTheDocument()
    expect(summary.getByText('24 / 40')).toBeInTheDocument()
    expect(summary.getByText('4')).toBeInTheDocument()
    expect(summary.getByText('2 / 1')).toBeInTheDocument()
    expect(summary.getByText(/zen.*modelo/)).toBeInTheDocument()
    expect(summary.getByText('1,820 USD')).toBeInTheDocument()
    expect(summary.getByText(/2026-09-02.*2026-10-05/)).toBeInTheDocument()
    expect(summary.getByText(/2026-10-06.*2026-10-12/)).toBeInTheDocument()
    expect(summary.getByText('Fin: Validada · validada')).toBeInTheDocument()
  })
  it('uses milestone API windows and terminal state without duplicating missing model', () => {
    render(<ResultsSummary mode="milestone" status="completed" run={{ state: 'VALIDATED', design_window: { from: '2026-09-02', to: '2026-10-05' }, holdout_window: { from: '2026-10-06', to: '2026-10-12' } }} />)
    expect(screen.getByText('Modelo: no disponible')).toBeInTheDocument()
    expect(screen.getByText('Diseño / Cribado: 2026-09-02 → 2026-10-05')).toBeInTheDocument()
    expect(screen.getByText('Holdout / Replay: 2026-10-06 → 2026-10-12')).toBeInTheDocument()
    expect(screen.getByText('Fin: Validada')).toBeInTheDocument()
  })
  it('does not imply validation for a completed AUTO run', () => {
    render(<ResultsSummary mode="auto" status="completed" run={{ total_strategies: 8, tested: 6, passed: 2 }} />)
    expect(screen.getByText('Corrida AUTO finalizada')).toBeInTheDocument()
    expect(screen.getByText('6 / 8')).toBeInTheDocument()
    expect(screen.getByText('2')).toBeInTheDocument()
    expect(screen.getAllByText('no disponible').length).toBeGreaterThan(0)
  })
  it.each([['REJECTED', 'Rechazada'], ['COMPLETED_NO_VALIDATED_CANDIDATE', 'Sin candidata validada'], ['FAILED', 'Fallida'], ['STOPPED', 'Detenida']])('translates terminal state %s with its reason', (state, label) => {
    render(<ResultsSummary mode="milestone" run={{ state, terminal_reason: 'motivo' }} />)
    expect(screen.getByText(`Fin: ${label} · motivo`)).toBeInTheDocument()
  })
  it('labels an absent iteration limit', () => {
    render(<ResultsSummary mode="milestone" run={{ total_tested: 10 }} />)
    expect(screen.getByText('10 / —')).toHaveAttribute('title', 'no informado por la API')
  })
  it('shows historical stage denominators and does not price a missing cost as zero', () => {
    render(<ResultsSummary mode="milestone" status="completed" run={{ state: 'VALIDATED', iterations_completed: 10, max_iterations: 10, total_passed: 1, validated_count: 1, candidates_count: 1, total_cost_usd: 0.1177134, elapsed_seconds: 0, created_at: '2026-12-10T21:15:00Z', completed_at: '2026-12-10T21:16:30Z' }} />)
    expect(screen.getByText('10/10 terminadas · Pasaron Cribado: 1 · 1 fila guardada · 1 validada (clase)')).toBeInTheDocument()
    expect(screen.getByText('0,118 USD')).toBeInTheDocument()
    expect(screen.getByText('1m 30s')).toBeInTheDocument()
    expect(screen.queryByText('0,000 USD')).not.toBeInTheDocument()
  })
  it('shows classic generated versus zero screened passes without a missing denominator', () => {
    render(<ResultsSummary mode="llm" status="completed" run={{ iterations_completed: 10, max_iterations: 10, total_passed: 0, validated_count: 0, candidates_count: 0, total_cost_usd: null }} />)
    expect(screen.getByText('10/10 terminadas · Pasaron Cribado: 0 · 0 filas guardadas · 0 validadas (clase)')).toBeInTheDocument()
    expect(screen.queryByText('0/?')).not.toBeInTheDocument()
    expect(screen.queryByText('0,000 USD')).not.toBeInTheDocument()
  })
  it('does not infer screening passes from saved strategy rows', () => {
    render(<ResultsSummary mode="milestone" run={{ iterations_completed: 10, max_iterations: 10, candidates_count: 1, validated_count: 1, state: 'VALIDATED' }} />)
    expect(screen.getByText(/Pasaron Cribado: no disponible/)).toBeInTheDocument()
    expect(screen.queryByText(/Pasaron Cribado: 1/)).not.toBeInTheDocument()
    expect(screen.queryByText(/1 filas/)).not.toBeInTheDocument()
  })
  it('labels a validated milestone without holdout or replay metrics as historical evidence unavailable', () => {
    render(<ResultsSummary mode="milestone" status="completed" run={{ state: 'VALIDATED', validated_count: 1, shortlist: [{ strategy_id: 1 }] }} />)
    expect(screen.getByText('Evidencia histórica no disponible')).toBeInTheDocument()
    expect(screen.queryByText('Una candidata validada en Replay')).not.toBeInTheDocument()
    expect(screen.queryByText('Aprobación · Replay Nautilus de ventana completa')).not.toBeInTheDocument()
  })
  it('distinguishes no validated candidate from an unfinished milestone', () => {
    const { rerender } = render(<ResultsSummary mode="milestone" status="completed" run={{ state: 'COMPLETED_NO_VALIDATED_CANDIDATE' }} />)
    expect(screen.getByText('Sin candidata validada')).toBeInTheDocument()
    rerender(<ResultsSummary mode="milestone" status="generating" run={{ state: 'GENERATING' }} />)
    expect(screen.getByText('Corrida en curso')).toBeInTheDocument()
  })
})

import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import RunHistory from './RunHistory'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => useGeneratorStore.setState(initial, true))

it('filters runs, loads a row and compares selected runs without ranking', () => {
  const loadRun = vi.fn()
  useGeneratorStore.setState({ ...initial, status: 'idle', loadRun, loadHistory: vi.fn(), runHistory: [
    { run_id: 'a', run_type: 'auto', status: 'completed', iters_total: 1234, total_generated: 10 },
    { run_id: 'b', run_type: 'llm', status: 'error', terminal_reason: 'failed' },
  ] }, true)
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  expect(screen.getByRole('columnheader', { name: 'Iteraciones' })).toBeInTheDocument()
  expect(screen.getByText('1.234')).toBeInTheDocument()
  expect(screen.getByTitle('failed')).toHaveTextContent('Fallida')
  fireEvent.click(screen.getByRole('button', { name: 'AUTO' }))
  expect(screen.queryByRole('button', { name: 'b' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Todos' }))
  fireEvent.change(screen.getByLabelText('Estado'), { target: { value: 'completed' } })
  expect(screen.queryByRole('button', { name: 'b' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Estado'), { target: { value: 'all' } })
  fireEvent.click(screen.getByRole('button', { name: 'a' }))
  expect(loadRun).toHaveBeenCalledWith('a')
  fireEvent.click(screen.getByRole('checkbox', { name: 'Comparar a' }))
  fireEvent.click(screen.getByRole('checkbox', { name: 'Comparar b' }))
  fireEvent.click(screen.getByRole('button', { name: 'Comparar (2/4)' }))
  const comparison = screen.getByRole('region', { name: 'Comparación de runs' })
  expect(within(comparison).getByText('Sin ranking ni ganador. Cribado es aproximado; Replay es evidencia separada.')).toBeInTheDocument()
  expect(within(comparison).getByText('Etapas')).toBeInTheDocument()
  expect(within(comparison).queryByText('Validadas (Replay)')).not.toBeInTheDocument()
})

it('shows enriched LLM history with localised state, dates and accessible deletion', () => {
  const deleteRun = vi.fn()
  useGeneratorStore.setState({ ...initial, loadHistory: vi.fn(), deleteRun, runHistory: [{ run_id: 'm', run_type: 'llm', status: 'completed' }], llmHistory: [{ run_id: 'm', run_type: 'llm', status: 'completed', lane: 'milestone', milestone_state: 'VALIDATED', terminal_reason: 'accepted', provider: 'zen', model: 'model-x', iterations_completed: 3, max_iterations: 10, candidates_count: 2, validated_count: 1, created_at: '2026-12-10T21:15:00' }] }, true)
  render(<RunHistory embedded />)
  expect(screen.getByText('LLM · milestone')).toBeVisible()
  expect(screen.getByText('zen / model-x')).toBeVisible()
  expect(screen.getByText('3 / 10')).toBeVisible()
  expect(screen.getByText('10/12/2026 21:15')).toBeVisible()
  expect(screen.getByTitle('accepted')).toHaveTextContent('Validada')
  expect(screen.getByRole('button', { name: 'Todos' })).toHaveAttribute('aria-pressed', 'true')
  fireEvent.click(screen.getByRole('button', { name: 'Eliminar corrida m' }))
  fireEvent.click(screen.getByRole('button', { name: 'Confirmar eliminación m' }))
  expect(deleteRun).toHaveBeenCalledWith('m')
})

it('filters by the displayed milestone state rather than the raw status', () => {
  useGeneratorStore.setState({ ...initial, loadHistory: vi.fn(), runHistory: [
    { run_id: 'validated', run_type: 'llm', status: 'completed', milestone_state: 'VALIDATED' },
    { run_id: 'classic', run_type: 'llm', status: 'completed' },
  ], llmHistory: [] }, true)
  render(<RunHistory embedded />)
  expect(screen.getByRole('option', { name: 'Validada' })).toHaveValue('VALIDATED')
  fireEvent.change(screen.getByLabelText('Estado'), { target: { value: 'VALIDATED' } })
  expect(screen.getByRole('button', { name: 'validated' })).toBeVisible()
  expect(screen.queryByRole('button', { name: 'classic' })).not.toBeInTheDocument()
})

it('limits comparison to four runs', () => {
  useGeneratorStore.setState({ ...initial, loadHistory: vi.fn(), runHistory: ['a', 'b', 'c', 'd', 'e'].map(run_id => ({ run_id, run_type: 'auto' })) }, true)
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  expect(screen.getByRole('button', { name: 'Comparar (0/4)' })).toBeDisabled()
  for (const id of ['a', 'b', 'c', 'd']) fireEvent.click(screen.getByRole('checkbox', { name: `Comparar ${id}` }))
  expect(screen.getByRole('checkbox', { name: 'Comparar e' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: 'Comparar (4/4)' }))
  expect(screen.getByRole('region', { name: 'Comparación de runs' })).toBeInTheDocument()
})

it('shows an empty history', () => {
  useGeneratorStore.setState({ ...initial, runHistory: [], loadHistory: vi.fn() }, true)
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  expect(screen.getByText('Sin runs registrados aun')).toBeInTheDocument()
})

const historical = (run: object) => {
  useGeneratorStore.setState({ ...initial, loadHistory: vi.fn(), runHistory: [run], llmHistory: [run] }, true)
  render(<RunHistory embedded />)
}

it('names milestone stages from passes and saved rows, not from candidates_count', () => {
  historical({ run_id: 'ms', run_type: 'llm', status: 'completed', lane: 'milestone', iterations_completed: 10, max_iterations: 10, total_passed: 1, validated_count: 1, candidates_count: 1, total_cost_usd: 0.1177134, elapsed_seconds: 0, created_at: '2026-12-10T21:15:00Z', completed_at: '2026-12-10T21:16:30Z' })
  expect(screen.getByRole('columnheader', { name: 'Pasaron Cribado' })).toBeVisible()
  expect(screen.getByRole('cell', { name: 'Pasaron Cribado: 1' })).toHaveTextContent(/^1$/)
  expect(screen.getByRole('cell', { name: '1 fila guardada' })).toHaveTextContent(/^1$/)
  expect(screen.getByRole('cell', { name: '1 validada (clase)' })).toHaveTextContent(/^1$/)
  expect(screen.queryByText('Pasaron Cribado: 1')).not.toBeInTheDocument()
  expect(screen.queryByText('10/10 terminadas · Pasaron Cribado: 1 · 1 fila guardada · 1 validada (clase)')).not.toBeInTheDocument()
  expect(screen.getByTitle(/incluyen fallos/)).toBeVisible()
  expect(screen.getByText('0,118 USD')).toBeVisible()
  expect(screen.getByText('1m 30s')).toBeVisible()
  expect(screen.queryByText('0/?')).not.toBeInTheDocument()
})

it('shows classic generated versus screened without inventing a denominator', () => {
  historical({ run_id: 'cl', run_type: 'llm', status: 'completed', lane: 'classic', iterations_completed: 10, max_iterations: 10, total_passed: 0, validated_count: 0, candidates_count: 0, total_cost_usd: null, elapsed_seconds: null })
  expect(screen.getByRole('cell', { name: 'Pasaron Cribado: 0' })).toHaveTextContent(/^0$/)
  expect(screen.getByRole('cell', { name: '0 filas guardadas' })).toHaveTextContent(/^0$/)
  expect(screen.getByRole('cell', { name: '0 validadas (clase)' })).toHaveTextContent(/^0$/)
  expect(screen.queryByText('Pasaron Cribado: 0')).not.toBeInTheDocument()
  expect(screen.queryByText('10/10 terminadas · Pasaron Cribado: 0 · 0 filas guardadas · 0 validadas (clase)')).not.toBeInTheDocument()
  expect(screen.getAllByText('no disponible').length).toBeGreaterThan(0)
  expect(screen.queryByText('0,000 USD')).not.toBeInTheDocument()
  expect(screen.queryByText('0/?')).not.toBeInTheDocument()
})

it('does not treat saved strategy rows as screening passes when the pass count is absent', () => {
  historical({ run_id: 'saved-only', run_type: 'llm', status: 'completed', lane: 'milestone', iterations_completed: 10, max_iterations: 10, validated_count: 1, candidates_count: 1 })
  expect(screen.getByRole('cell', { name: 'Pasaron Cribado: no disponible' })).toHaveTextContent('—')
  expect(screen.getByRole('cell', { name: '1 fila guardada' })).toHaveTextContent(/^1$/)
  expect(screen.getByRole('cell', { name: '1 validada (clase)' })).toHaveTextContent(/^1$/)
  expect(screen.queryByText('Pasaron Cribado: no disponible')).not.toBeInTheDocument()
  expect(screen.queryByText('10/10 terminadas · Pasaron Cribado: no disponible · 1 fila guardada · 1 validada (clase)')).not.toBeInTheDocument()
  expect(screen.queryByRole('cell', { name: /Pasaron Cribado: 1/ })).not.toBeInTheDocument()
  expect(screen.queryByText(/1 filas/)).not.toBeInTheDocument()
})

it('shows a timestamp duration in comparison and does not claim zero when timestamps are missing', () => {
  useGeneratorStore.setState({ ...initial, loadHistory: vi.fn(), runHistory: [
    { run_id: 't1', run_type: 'auto', status: 'completed', elapsed_seconds: 0, created_at: '2026-12-10T21:15:00Z', completed_at: '2026-12-10T21:16:30Z' },
    { run_id: 't2', run_type: 'auto', status: 'completed', elapsed_seconds: 0 },
  ], llmHistory: [{ run_id: 't1', elapsed_seconds: 0 }] }, true)
  render(<RunHistory embedded />)
  fireEvent.click(screen.getByRole('checkbox', { name: 'Comparar t1' }))
  fireEvent.click(screen.getByRole('checkbox', { name: 'Comparar t2' }))
  fireEvent.click(screen.getByRole('button', { name: 'Comparar (2/4)' }))
  const comparison = screen.getByRole('region', { name: 'Comparación de runs' })
  expect(within(comparison).getByText('1m 30s')).toBeVisible()
  expect(within(comparison).queryByText('0s')).not.toBeInTheDocument()
  expect(screen.queryByText('0s')).not.toBeInTheDocument()
})

it('keeps a positive elapsed value ahead of timestamps', () => {
  historical({ run_id: 'timed', run_type: 'llm', status: 'completed', lane: 'classic', iterations_completed: 1, max_iterations: 1, total_passed: 0, validated_count: 0, candidates_count: 0, elapsed_seconds: 45, created_at: '2026-12-10T21:15:00Z', completed_at: '2026-12-10T22:15:00Z' })
  expect(screen.getByText('45s')).toBeVisible()
  expect(screen.queryByText('1h 0m')).not.toBeInTheDocument()
})

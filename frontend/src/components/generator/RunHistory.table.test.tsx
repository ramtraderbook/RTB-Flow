import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'

const historyCss = readFileSync('src/components/generator/RunHistory.css', 'utf8')
import { afterEach, expect, it, vi } from 'vitest'
import RunHistory from './RunHistory'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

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
  expect(screen.getByTitle('motivo no reconocido')).toHaveTextContent('Fallida')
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
  expect(screen.queryByText('Sin ranking ni ganador. Cribado es aproximado; Replay es evidencia separada.')).not.toBeInTheDocument()
  fireEvent.focus(within(comparison).getByRole('button', { name: 'Ayuda: Comparación de runs' }))
  expect(screen.getByText('Sin ranking ni ganador. Cribado es aproximado; Replay es evidencia separada.')).toBeInTheDocument()
  fireEvent.blur(within(comparison).getByRole('button', { name: 'Ayuda: Comparación de runs' }))
  for (const [label, full] of [
    ['Ayuda: Validada', 'Validada (clase) pasó Replay fresco acotado; no significa rentabilidad ni aprobación.'],
    ['Ayuda: Ventana histórica y rechazos', 'Ventana histórica y rechazos: Sin datos · requiere backend'],
  ]) {
    expect(screen.queryByText(full)).not.toBeInTheDocument()
    const trigger = within(comparison).getByRole('button', { name: label })
    fireEvent.focus(trigger)
    expect(screen.getByRole('tooltip')).toHaveTextContent(full)
    fireEvent.blur(trigger)
  }
  expect(within(comparison).getByText('Validadas (Replay)')).toBeInTheDocument()
})

it('shows enriched LLM history with localised state, dates and accessible deletion', () => {
  const deleteRun = vi.fn()
  useGeneratorStore.setState({ ...initial, loadHistory: vi.fn(), deleteRun, runHistory: [{ run_id: 'm', run_type: 'llm', status: 'completed' }], llmHistory: [{ run_id: 'm', run_type: 'llm', status: 'completed', lane: 'milestone', milestone_state: 'VALIDATED', terminal_reason: 'accepted', provider: 'zen', model: 'model-x', iterations_completed: 3, max_iterations: 10, candidates_count: 2, validated_count: 1, created_at: '2026-12-10T21:15:00Z' }] }, true)
  render(<RunHistory embedded />)
  expect(screen.getByText('LLM · milestone')).toBeVisible()
  expect(screen.getByText('zen / model-x')).toBeVisible()
  expect(screen.getByText('3 / 10')).toBeVisible()
  expect(screen.getByText('2026-12-10 21:15 UTC')).toBeVisible()
  expect(screen.getByTitle('motivo no reconocido')).toHaveTextContent('Validada')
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

it('searches and filters lanes and opens an honest comparison as selection changes', () => {
  useGeneratorStore.setState({ ...initial, loadHistory: vi.fn(), runHistory: [
    { run_id: 'a', run_type: 'llm', lane: 'classic', model: 'alpha', iters_total: 4, iters_passed: 2 },
    { run_id: 'b', run_type: 'llm', lane: 'milestone', model: 'beta' },
  ], llmHistory: [] }, true)
  render(<RunHistory embedded />)
  fireEvent.change(screen.getByLabelText('Buscar'), { target: { value: 'beta' } })
  expect(screen.queryByRole('button', { name: 'a' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Buscar'), { target: { value: '' } })
  fireEvent.change(screen.getByLabelText('Carril'), { target: { value: 'classic' } })
  expect(screen.queryByRole('button', { name: 'b' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Carril'), { target: { value: 'all' } })
  fireEvent.click(screen.getByRole('checkbox', { name: 'Comparar a' }))
  fireEvent.click(screen.getByRole('checkbox', { name: 'Comparar b' }))
  const comparison = screen.getByRole('region', { name: 'Comparación de runs' })
  expect(within(comparison).getAllByText('Sin datos · requiere backend').length).toBeGreaterThan(0)
  fireEvent.focus(within(comparison).getByRole('button', { name: 'Ayuda: Validada' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent(/no significa rentabilidad ni aprobación/)
  fireEvent.blur(within(comparison).getByRole('button', { name: 'Ayuda: Validada' }))
  fireEvent.click(screen.getByRole('button', { name: 'Limpiar selección' }))
  expect(screen.queryByRole('region', { name: 'Comparación de runs' })).not.toBeInTheDocument()
})

it('renders available LLM and AUTO stage counts and marks unavailable counts', () => {
  useGeneratorStore.setState({ ...initial, loadHistory: vi.fn(), llmHistory: [], runHistory: [
    { run_id: 'llm-counts', run_type: 'llm', iterations_completed: 8, max_iterations: 10, iters_passed: 4, candidates_count: 3, validated_count: 1 },
    { run_id: 'auto-counts', run_type: 'auto', total_generated: 10, total_tested: 8, total_passed: 4 },
    { run_id: 'empty-counts', run_type: 'llm' },
  ] }, true)
  render(<RunHistory embedded />)
  const row = (id: string) => screen.getByRole('button', { name: id }).closest('tr')!
  const llm = within(row('llm-counts')).getByLabelText('Etapas llm-counts')
  expect(llm).toHaveTextContent('8 / 4 / — / 1')
  expect(within(llm).getByLabelText('Guardadas: Sin datos')).toHaveTextContent('—')
  expect(llm.querySelectorAll('.gen-history-stage-fill')).toHaveLength(3)
  expect(llm.querySelector('.gen-history-stage-fill')).toHaveStyle({ width: '80%' })
  expect(llm).toHaveClass('gen-history-stages')
  expect(llm.querySelector('.gen-history-stage-bars')).toHaveAttribute('aria-hidden', 'true')
  const auto = within(row('auto-counts')).getByLabelText('Etapas auto-counts')
  expect(auto).toHaveTextContent('8 / 4 / — / —')
  expect(auto).toHaveAttribute('title', expect.stringContaining('Generadas 10'))
  expect(within(auto).getAllByTitle('Sin datos')).toHaveLength(2)
  const empty = within(row('empty-counts')).getByLabelText('Etapas empty-counts')
  expect(empty).toHaveTextContent('— / — / — / —')
  expect(within(empty).getAllByTitle('Sin datos')).toHaveLength(4)
  expect(empty.querySelectorAll('.gen-history-stage-fill')).toHaveLength(0)
})

it('translates in_progress in history, filters and comparison', () => {
  useGeneratorStore.setState({ ...initial, runId: 'active', status: 'generating', loadHistory: vi.fn(), llmHistory: [], runHistory: [
    { run_id: 'active', run_type: 'llm', status: 'in_progress' },
    { run_id: 'done', run_type: 'auto', status: 'completed' },
  ] }, true)
  render(<RunHistory embedded />)
  expect(within(screen.getByRole('button', { name: 'active' }).closest('tr')!).getByText('Generando')).toBeVisible()
  expect(screen.getByRole('option', { name: 'Generando' })).toHaveValue('in_progress')
  fireEvent.click(screen.getByRole('checkbox', { name: 'Comparar active' }))
  fireEvent.click(screen.getByRole('checkbox', { name: 'Comparar done' }))
  expect(within(screen.getByRole('region', { name: 'Comparación de runs' })).getByText('Generando')).toBeVisible()
})

it('renders completed classic and unfinished milestone history honestly', () => {
  useGeneratorStore.setState({ ...initial, loadHistory: vi.fn(), llmHistory: [], runHistory: [
    { run_id: 'unfinished', run_type: 'llm', status: 'completed', milestone_state: 'VALIDATING', active: false },
    { run_id: 'classic-done', run_type: 'llm', status: 'completed', lane: 'classic' },
  ] }, true)
  render(<RunHistory embedded />)
  expect(within(screen.getByRole('button', { name: 'unfinished' }).closest('tr')!).getByText('Validación sin terminar')).toBeVisible()
  expect(within(screen.getByRole('button', { name: 'classic-done' }).closest('tr')!).getByText('Completada')).toBeVisible()
})

it('keeps history primary text readable and the table internally scrollable', () => {
  expect(historyCss).toMatch(/\.gen-history table\s*\{[^}]*font-size:\s*12px/)
  expect(historyCss).toMatch(/:is\(th,td\)\s*\{[^}]*height:\s*36px;\s*padding:\s*6px 8px/)
  expect(historyCss).toMatch(/\.gen-history td small\s*\{[^}]*font-size:\s*11px/)
  expect(historyCss).toMatch(/\.gen-history-scroll\s*\{[^}]*overflow:\s*auto/)
})

it('uses the shared Spanish state in the inactive milestone toast', async () => {
  const showToast = vi.fn()
  useGeneratorStore.setState({ ...initial, status: 'idle', loadHistory: vi.fn(), showToast, llmHistory: [], runHistory: [{ run_id: 'm', run_type: 'llm', lane: 'milestone' }] }, true)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => url.includes('/active') ? { active: false } : { state: 'VALIDATING', shortlist: [] } })))
  render(<RunHistory embedded />)
  fireEvent.click(screen.getByRole('button', { name: 'm' }))
  await waitFor(() => expect(showToast).toHaveBeenCalledWith('Milestone en estado Validación sin terminar sin proceso activo verificable: se muestra como detenido.', 'info'))
  vi.unstubAllGlobals()
})

it('shows an empty history', () => {
  useGeneratorStore.setState({ ...initial, runHistory: [], loadHistory: vi.fn() }, true)
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  expect(screen.getByText('Sin runs registrados aun')).toBeInTheDocument()
})

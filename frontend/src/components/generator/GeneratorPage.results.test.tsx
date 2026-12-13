import AutoResults from './results/AutoResults'
import { afterEach, expect, it, vi } from 'vitest'
import { act, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import GeneratorPage from '../../pages/GeneratorPage'
import { useGeneratorStore } from '../../hooks/useGenerator'

vi.mock('./ConfigPanel', () => ({ default: () => null }))
vi.mock('./ProgressPanel', () => ({ default: () => null }))
vi.mock('./ResultsTable', () => ({ default: () => <div>Legacy results table marker</div> }))
vi.mock('./LLMResultsPanel', () => ({ default: () => <div>New LLM results marker</div> }))
vi.mock('./RunHistory', () => ({ default: () => null }))

const initial = useGeneratorStore.getState()
afterEach(() => act(() => useGeneratorStore.setState(initial, true)))

it.each(['llm', 'milestone'])('does not render legacy ResultsTable for %s results', (runType) => {
  useGeneratorStore.setState({ runType, runId: 'run-1', loadStatus: vi.fn(), loadHistory: vi.fn(), loadLLMHistory: vi.fn(), loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() })
  render(<MemoryRouter initialEntries={['/?tab=results']}><GeneratorPage /></MemoryRouter>)
  expect(screen.getByText('New LLM results marker')).toBeVisible()
  expect(screen.queryByText('Legacy results table marker')).not.toBeInTheDocument()
})


it('uses explicitly selected idle history even when the run IDs match', () => {
  useGeneratorStore.setState({ runId: 'same', selectedRunId: 'same', status: 'idle', runHistory: [{ run_id: 'same', status: 'completed', total_tested: 0, total_generated: 10, total_passed: 0, elapsed_seconds: 65 }], progress: { run_id: 'same', tested: 9, total_strategies: 20, passed: 8, elapsed_seconds: 99 } })
  render(<AutoResults />)
  const summary = within(screen.getByRole('region', { name: 'Resumen de la corrida' }))
  expect(summary.getByText('Corrida AUTO finalizada')).toBeVisible()
  expect(summary.getByText('0 / 10')).toBeVisible()
  expect(summary.getByText('0 pasaron')).toBeVisible()
  expect(summary.getByText('1m 5s')).toBeVisible()
})

it('uses matching active progress, and does not invent missing historical counts', () => {
  useGeneratorStore.setState({ runId: 'live', selectedRunId: 'live', status: 'generating', runHistory: [{ run_id: 'live', status: 'completed', total_tested: 7 }, { run_id: 'old', status: 'completed' }], progress: { run_id: 'live', tested: 0, total_strategies: 5, passed: 0 } })
  const view = render(<AutoResults />)
  expect(screen.getByText('Corrida en curso')).toBeVisible()
  expect(screen.getByText('0 / 5')).toBeVisible()
  expect(screen.getByText('0 pasaron')).toBeVisible()
  act(() => { useGeneratorStore.setState({ selectedRunId: 'old' }) })
  view.rerender(<AutoResults />)
  const summary = within(screen.getByRole('region', { name: 'Resumen de la corrida' }))
  expect(summary.getByText('Corrida AUTO finalizada')).toBeVisible()
  expect(summary.queryByText('0 / 5')).not.toBeInTheDocument()
  expect(summary.queryByText('0 pasaron')).not.toBeInTheDocument()
  expect(summary.getAllByText('Sin datos · requiere backend').length).toBeGreaterThan(0)
})

it('keeps matching terminal progress until its history row arrives', () => {
  useGeneratorStore.setState({ runType: 'auto', runId: 'gen_current', selectedRunId: 'gen_current', status: 'generating', runHistory: [], loadHistory: vi.fn(), progress: { run_id: 'gen_current', tested: 0, total_strategies: 4, passed: 0 } })
  render(<AutoResults />)
  expect(screen.getByText('0 / 4')).toBeVisible()
  act(() => useGeneratorStore.getState().syncProgress({ run_id: 'gen_current', run_type: 'auto', status: 'completed', tested: 4, total_strategies: 4, passed: 1 }))
  const summary = within(screen.getByRole('region', { name: 'Resumen de la corrida' }))
  expect(summary.getByText('Corrida AUTO finalizada')).toBeVisible()
  expect(summary.getByText('4 / 4')).toBeVisible()
  expect(summary.getByText('1 pasaron')).toBeVisible()
  act(() => useGeneratorStore.setState({ runHistory: [{ run_id: 'gen_current', status: 'completed', total_tested: 0, total_generated: 4, total_passed: 0 }] }))
  expect(summary.getByText('0 / 4')).toBeVisible()
  expect(summary.getByText('0 pasaron')).toBeVisible()
})

it('does not use terminal progress for a different selected run or idle status', () => {
  useGeneratorStore.setState({ runId: 'current', selectedRunId: 'old', status: 'completed', runHistory: [], progress: { run_id: 'current', status: 'completed', tested: 4, total_strategies: 4 } })
  render(<AutoResults />)
  expect(screen.queryByText('Corrida AUTO finalizada')).not.toBeInTheDocument()
  expect(screen.queryByText('4 / 4')).not.toBeInTheDocument()
  act(() => useGeneratorStore.setState({ selectedRunId: 'current', status: 'idle' }))
  expect(screen.queryByText('Corrida AUTO finalizada')).not.toBeInTheDocument()
  expect(screen.queryByText('4 / 4')).not.toBeInTheDocument()
})

it('binds historical AUTO status to the selected run', () => {
  useGeneratorStore.setState({ runId: 'live', selectedRunId: 'old', status: 'generating', runHistory: [{ run_id: 'old', status: 'completed' }], progress: { run_id: 'live', tested: 3 } })
  render(<AutoResults />)
  expect(screen.getByText('Corrida AUTO finalizada')).toBeVisible()
  expect(screen.queryByText('Corrida en curso')).not.toBeInTheDocument()
})

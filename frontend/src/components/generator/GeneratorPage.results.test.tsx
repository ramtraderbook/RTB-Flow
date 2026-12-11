import { afterEach, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import GeneratorPage from '../../pages/GeneratorPage'
import { useGeneratorStore } from '../../hooks/useGenerator'

vi.mock('./ConfigPanel', () => ({ default: () => null }))
vi.mock('./ProgressPanel', () => ({ default: () => null }))
vi.mock('./ResultsTable', () => ({ default: () => <div>Legacy results table marker</div> }))
vi.mock('./LLMResultsPanel', () => ({ default: () => <div>New LLM results marker</div> }))
vi.mock('./RunHistory', () => ({ default: () => null }))

const initial = useGeneratorStore.getState()
afterEach(() => useGeneratorStore.setState(initial, true))

it.each(['llm', 'milestone'])('does not render legacy ResultsTable for %s results', (runType) => {
  useGeneratorStore.setState({ runType, runId: 'run-1', loadStatus: vi.fn(), loadHistory: vi.fn(), loadLLMHistory: vi.fn(), loadLLMIterations: vi.fn(), loadLLMTop: vi.fn() })
  render(<MemoryRouter initialEntries={['/?tab=results']}><GeneratorPage /></MemoryRouter>)
  expect(screen.getByText('New LLM results marker')).toBeVisible()
  expect(screen.queryByText('Legacy results table marker')).not.toBeInTheDocument()
})

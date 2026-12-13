import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import AIAnalysisPanel from './AIAnalysisPanel'

vi.mock('../hooks/useAnalysis', () => ({ default: () => ({
  history: [{ llm_usage: { model: 'gpt-test' } }],
  historyLoading: false, models: [], userContext: '',
}) }))

afterEach(cleanup)

it('renders a history model badge in the informational data tone', () => {
  render(<MemoryRouter><AIAnalysisPanel /></MemoryRouter>)
  expect(screen.getByText('GPT-test').style.color).toBe('var(--color-info)')
})

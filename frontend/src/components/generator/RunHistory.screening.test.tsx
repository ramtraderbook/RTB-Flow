import { render, screen, fireEvent } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import RunHistory from './RunHistory'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => useGeneratorStore.setState(initial, true))

it('labels LLM history counts as Cribado candidates', () => {
  useGeneratorStore.setState({ runHistory: [{ run_id: 'llm_a', iters_passed: 2, iters_total: 4 }], loadHistory: vi.fn() })
  render(<RunHistory />)
  fireEvent.click(screen.getByRole('button', { name: /Historial de Runs/ }))
  expect(screen.getByText(/2\/4 candidatas de Cribado/)).toBeInTheDocument()
})

import { expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import RunHistory from './RunHistory'
import { useGeneratorStore } from '../../hooks/useGenerator'

it('S3 does not interpret a migrated combinator default as explicit AUTO evidence for a legacy manual YAML run', () => {
  const initial = useGeneratorStore.getInitialState()
  const row = { run_id: 'gen_123', run_type: 'combinator', mode: 'manual', status: 'completed', total_tested: 1, total_passed: 1, launch_mode: 'manual' }
  useGeneratorStore.setState({ ...initial, runHistory: [row], loadHistory: vi.fn(), loadRun: vi.fn() }, true)
  try {
    render(<RunHistory embedded />)
    fireEvent.click(screen.getByRole('button', { name: row.run_id }))
    expect.soft(screen.queryByText(/Modo: MANUAL/)).toBeVisible()
    expect(useGeneratorStore.getState().runType).toBe('manual')
  } finally {
    useGeneratorStore.setState(initial, true)
  }
})

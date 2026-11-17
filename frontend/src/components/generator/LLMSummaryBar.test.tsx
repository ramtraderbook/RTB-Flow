import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import LLMSummaryBar from './LLMSummaryBar'

describe('LLMSummaryBar', () => {
  it('describes target as screening candidates', () => {
    render(<LLMSummaryBar runStatus={{ status: 'completed', stop_reason: 'target_reached' }} iterations={[]} />)
    expect(screen.getByText(/Candidatas de Cribado alcanzadas/)).toBeInTheDocument()
  })
  it('counts duplicates separately rather than as failures', () => {
    render(<LLMSummaryBar runStatus={{ max_iterations: 4 }} iterations={[{ outcome: 'pass' }, { outcome: 'duplicate' }, { outcome: 'fail_fitness' }, { outcome: 'skipped' }]} />)
    expect(within(screen.getByText('FAIL').parentElement!).getByText('1')).toBeInTheDocument()
    expect(within(screen.getByText('duplicadas').parentElement!).getByText('1')).toBeInTheDocument()
  })
})

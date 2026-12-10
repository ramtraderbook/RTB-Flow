import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import LLMIterationsTable from './LLMIterationsTable'

describe('LLMIterationsTable', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('opens the conversation for the selected iteration', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => [{
      phase: 'planner', attempt: 1, model: 'test-model', tokens_in: 1234, tokens_out: 20,
      cost: 0.125, messages: [{ role: 'user', content: 'mi mensaje' }], response: 'mi respuesta',
    }] })
    vi.stubGlobal('fetch', fetchMock)
    render(<LLMIterationsTable iterations={[{ id: 1, run_id: 'llm_test', iteration: 2, outcome: 'fail_parse' }]} />)
    fireEvent.click(screen.getByRole('button', { name: 'Ver conversación' }))
    expect(await screen.findByText('mi mensaje')).toBeInTheDocument()
    expect(screen.getByText('mi respuesta')).toBeInTheDocument()
    expect(screen.getByText(/test-model/)).toBeInTheDocument()
    expect(screen.getByText(/1\.234/)).toBeInTheDocument()
    expect(screen.getByText(/0,125/)).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledWith('/api/generator/llm/runs/llm_test/transcript?iteration=2', expect.anything())
  })

  it('shows the historical 404 state', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 404 }))
    render(<LLMIterationsTable iterations={[{ id: 1, run_id: 'llm_old', iteration: 1, outcome: 'fail_parse' }]} />)
    fireEvent.click(screen.getByRole('button', { name: 'Ver conversación' }))
    expect(await screen.findByText('Sin transcripción (corrida anterior a esta función)')).toBeInTheDocument()
  })

  it('shows same-thesis annotation separately from the fitness rejection', () => {
    render(<LLMIterationsTable iterations={[{ id: 1, outcome: 'fail_fitness', filter_failures: ['PF bajo'], cross_run_note: 'same thesis as run prior strategy 1' }]} />)
    expect(screen.getByText(/Misma tesis: same thesis as run prior strategy 1/)).toBeInTheDocument()
    expect(screen.getAllByText('PF bajo').length).toBeGreaterThan(0)
  })
})

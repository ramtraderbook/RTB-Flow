import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import LLMIterationsTable from './LLMIterationsTable'

describe('LLMIterationsTable', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('renders a compact empty state without the results filler class', () => {
    render(<LLMIterationsTable iterations={[]} />)
    const empty = screen.getByText('Sin iteraciones aun').parentElement!
    expect(empty).toHaveClass('llm-iterations-empty')
    expect(empty).not.toHaveClass('llm-results-internal-scroll')
  })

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

  it('labels screening metrics approximate and withholds YAML and trades for LLM and parse failures', () => {
    render(<LLMIterationsTable iterations={[
      { id: 1, run_id: 'r', iteration: 1, outcome: 'fail_llm', yaml_content: 'x', strategy_id: 1, total_trades: 2 },
      { id: 2, run_id: 'r', iteration: 2, outcome: 'fail_parse', yaml_content: 'x', strategy_id: 2, total_trades: 2 },
      { id: 4, run_id: 'r', iteration: 4, outcome: 'fail_provider', yaml_content: 'x', strategy_id: 4, total_trades: 2 },
      { id: 3, run_id: 'r', iteration: 3, outcome: 'pass', yaml_content: 'x', strategy_id: 3, total_trades: 2 },
    ]} />)
    expect(screen.getByText('P&L aprox.')).toBeInTheDocument()
    expect(screen.getByText('PF aprox.')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'YAML' })).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: 'Trades' })).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: 'Ver conversación' })).toHaveLength(4)
  })

  it('keeps ascending order by default and allows newest first without losing actions', () => {
    const rows = [
      { id: 2, iteration_number: 2, run_id: 'r', outcome: 'pass', strategy_name: 'Segunda', yaml_content: 'x', strategy_id: 2, total_trades: 1 },
      { id: 1, iteration_number: 1, run_id: 'r', outcome: 'fail_parse', strategy_name: 'Primera' },
    ]
    render(<LLMIterationsTable iterations={rows} />)
    const names = () => screen.getAllByRole('row').slice(1).map(row => row.textContent)
    expect(names()).toEqual([expect.stringContaining('Primera'), expect.stringContaining('Segunda')])
    fireEvent.change(screen.getByLabelText('Orden'), { target: { value: 'desc' } })
    expect(names()).toEqual([expect.stringContaining('Segunda'), expect.stringContaining('Primera')])
    expect(screen.getAllByRole('button', { name: 'Ver conversación' })).toHaveLength(2)
    expect(screen.getByRole('button', { name: 'YAML' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Trades' })).toBeInTheDocument()
  })

  it('orders rows by iteration when iteration_number is absent', () => {
    render(<LLMIterationsTable iterations={[
      { id: 2, iteration: 2, outcome: 'pass', strategy_name: 'Segunda' },
      { id: 1, iteration: 1, outcome: 'pass', strategy_name: 'Primera' },
    ]} />)
    const names = () => screen.getAllByRole('row').slice(1).map(row => row.textContent)
    expect(names()).toEqual([expect.stringContaining('Primera'), expect.stringContaining('Segunda')])
    fireEvent.change(screen.getByLabelText('Orden'), { target: { value: 'desc' } })
    expect(names()).toEqual([expect.stringContaining('Segunda'), expect.stringContaining('Primera')])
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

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

  it('keeps the classic empty copy when no milestone explanation is supplied', () => {
    render(<LLMIterationsTable iterations={[]} />)
    expect(screen.getByText('Sin iteraciones aun')).toBeInTheDocument()
  })

  it('does not claim an empty milestone has no iterations when ten were recorded', () => {
    render(<LLMIterationsTable iterations={[]} emptyMessage="Este carril no lista filas de iteraciones clásicas. El embudo informa 10 iteraciones." />)
    expect(screen.queryByText('Sin iteraciones aun')).not.toBeInTheDocument()
    expect(screen.getByText(/informa 10 iteraciones/)).toBeInTheDocument()
  })

  it('labels screening financial columns as approximate Cribado, not Replay', () => {
    render(<LLMIterationsTable iterations={[{ id: 1, run_id: 'classic-1', iteration: 1, outcome: 'pass', net_profit: 12.5, profit_factor: 1.4, win_rate: 55, max_drawdown_pct: 3.2, total_trades: 8, cost_usd: 0.1 }]} />)
    expect(screen.getByText(/aproximadas del Cribado/)).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'P&L aprox.' })).toHaveAttribute('title', expect.stringMatching(/Cribado/))
    expect(screen.getByRole('columnheader', { name: 'PF aprox.' })).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'WR% aprox.' })).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'DD% aprox.' })).toBeInTheDocument()
    expect(screen.queryByRole('columnheader', { name: 'NET P&L' })).not.toBeInTheDocument()
  })

  it('shows same-thesis annotation separately from the fitness rejection', () => {
    render(<LLMIterationsTable iterations={[{ id: 1, outcome: 'fail_fitness', filter_failures: ['PF bajo'], cross_run_note: 'same thesis as run prior strategy 1' }]} />)
    expect(screen.getByText(/Misma tesis: same thesis as run prior strategy 1/)).toBeInTheDocument()
    expect(screen.getAllByText('PF bajo').length).toBeGreaterThan(0)
  })

  it('renders Spanish outcome headings and readable 12px missing values without recoloring profit', () => {
    render(<LLMIterationsTable iterations={[{ id: 1, iteration: 1, outcome: 'pass', strategy_name: null, net_profit: 12.5, profit_factor: null, win_rate: null, max_drawdown_pct: null, total_trades: null, cost_usd: null, latency_ms: null }]} />)
    const resultado = screen.getByRole('columnheader', { name: 'Resultado' })
    expect(resultado).toHaveStyle({ color: '#A7B3D0', fontSize: '12px' })
    expect(screen.queryByRole('columnheader', { name: 'OUTCOME' })).not.toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'Latencia' })).toHaveStyle({ fontSize: '12px' })
    expect(screen.getByRole('columnheader', { name: 'Operaciones' })).toBeInTheDocument()
    expect(screen.getByText(/\+\$.*12,50|\+12,50/)).toHaveStyle({ color: '#4ade80' })
    for (const dash of screen.getAllByText('—')) expect(dash).toHaveStyle({ color: '#A7B3D0' })
  })

  it('keeps the milestone empty explanation readable at 12px', () => {
    render(<LLMIterationsTable iterations={[]} emptyMessage="Este carril no lista filas de iteraciones clásicas." />)
    expect(screen.getByText(/no lista filas/)).toHaveStyle({ color: '#A7B3D0', fontSize: '12px' })
  })

  it('names the actions column with visible header text', () => {
    render(<LLMIterationsTable iterations={[{ id: 1, run_id: 'classic-1', iteration: 1, outcome: 'pass', net_profit: 12.5 }]} />)
    const headers = screen.getAllByRole('columnheader')
    const actions = screen.getByRole('columnheader', { name: 'Acciones' })
    expect(headers).toHaveLength(14)
    expect(headers[13]).toBe(actions)
    expect(actions).toHaveTextContent('Acciones')
    expect(actions.textContent).toBe('Acciones')
    expect(screen.getByRole('columnheader', { name: 'P&L aprox.' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ver conversación' })).toBeInTheDocument()
  })
})

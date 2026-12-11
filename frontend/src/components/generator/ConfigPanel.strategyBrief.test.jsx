import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import ConfigPanel from './ConfigPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'


function mockFetch() {
  return vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) }))
}


describe('ConfigPanel strategy brief', () => {
  const initialState = useGeneratorStore.getState()

  beforeEach(() => {
    global.fetch = mockFetch()
  })

  afterEach(() => {
    vi.restoreAllMocks()
    useGeneratorStore.setState(initialState, true)
  })

  it('shows precise screening in both tabs without legacy mode selectors', () => {
    render(<ConfigPanel />)
    expect(screen.getByText('Cribado Nautilus (precise)')).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: 'Fast' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('LLM'))
    expect(screen.getByText('Cribado Nautilus (precise)')).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: 'Fast' })).not.toBeInTheDocument()
  })

  it('sends precise in AUTO even when the current config is legacy fast', () => {
    const current = useGeneratorStore.getState()
    const startRun = vi.fn()
    useGeneratorStore.setState({ config: { ...current.config, combinator: { ...current.config.combinator, backtest_mode: 'fast' } }, startRun })
    render(<ConfigPanel />)
    fireEvent.click(screen.getByRole('button', { name: 'Lanzar búsqueda AUTO' }))
    expect(startRun).toHaveBeenCalledWith(expect.objectContaining({ combinator: expect.objectContaining({ backtest_mode: 'precise' }) }))
  })

  it('keeps depth-only legacy full disabled with one styled warning', () => {
    const current = useGeneratorStore.getState()
    useGeneratorStore.setState({ config: { ...current.config, combinator: { ...current.config.combinator, modules: ['depth'], backtest_mode: 'full' } } })
    render(<ConfigPanel />)
    expect(screen.getByRole('button', { name: 'Lanzar búsqueda AUTO' })).toBeDisabled()
    expect(screen.getByText(/Selecciona al menos General o Order Flow/)).toBeInTheDocument()
    expect(screen.queryByText('Seleccioná General u Order Flow para iniciar.')).not.toBeInTheDocument()
  })

  it('does not mark optional individual modules required', () => {
    render(<ConfigPanel />)
    expect(screen.getByRole('checkbox', { name: 'General' })).not.toBeChecked()
    expect(screen.queryByText('REQUERIDO')).not.toBeInTheDocument()
  })

  it('explains disabled launch requirements', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))
    expect(screen.getByText('Completá el brief de estrategia para iniciar.')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('STRATEGY BRIEF'), { target: { value: 'Hypothesis' } })
    expect(screen.queryByText('Completá el brief de estrategia para iniciar.')).not.toBeInTheDocument()
  })

  it('renders a required bounded natural-language input and stores operator text', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))

    const input = screen.getByLabelText('STRATEGY BRIEF')
    expect(input).toHaveAttribute('required')
    expect(input).toHaveAttribute('maxlength', '4000')

    fireEvent.change(input, { target: { value: 'Scalp a CVD continuation after absorption.' } })
    expect(useGeneratorStore.getState().config.llm.strategy_brief).toBe(
      'Scalp a CVD continuation after absorption.',
    )
  })

  it('keeps LLM launch disabled until the brief contains non-whitespace text', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))
    const launch = screen.getByRole('button', { name: 'Lanzar búsqueda' })
    const input = screen.getByLabelText('STRATEGY BRIEF')

    expect(launch).toBeDisabled()
    fireEvent.change(input, { target: { value: '   ' } })
    expect(launch).toBeDisabled()
    fireEvent.change(input, { target: { value: 'Trade a momentum pullback.' } })
    expect(launch).toBeEnabled()
  })

  it.each([
    ['missing', undefined],
    ['non-string', null],
  ])('normalizes a %s strategy brief from a legacy partial config', (_label, legacyValue) => {
    const current = useGeneratorStore.getState()
    const legacyLLM = { ...current.config.llm }
    if (legacyValue === undefined) delete legacyLLM.strategy_brief
    else legacyLLM.strategy_brief = legacyValue
    useGeneratorStore.setState({
      config: { ...current.config, llm: legacyLLM },
    })

    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))

    expect(screen.getByLabelText('STRATEGY BRIEF')).toHaveValue('')
    expect(screen.getByText(`0/${4000}`)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Lanzar búsqueda' })).toBeDisabled()
  })
})

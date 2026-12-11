import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'

const NAVY = [11, 16, 38]
const DEEP = [18, 26, 58]

function contrastRatio(color, background) {
  const match = String(color).match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/)
  if (!match) throw new Error(`unreadable color ${color}`)
  const lin = (channel) => { const c = channel / 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4 }
  const L = (r, g, b) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
  const fg = L(+match[1], +match[2], +match[3])
  const bg = L(...background)
  return (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05)
}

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

  it('names the brief in Spanish and keeps its counter readable on navy', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))
    const input = screen.getByLabelText('Brief de estrategia')
    expect(input).toHaveAttribute(
      'placeholder',
      'Describí la hipótesis de trading, el setup, la confirmación y las restricciones que el LLM debe explorar.',
    )
    expect(input).not.toHaveAttribute('placeholder', expect.stringMatching(/hypothesis/i))
    const counter = screen.getByText('0/4000')
    expect(Number.parseFloat(counter.style.fontSize)).toBeLessThan(18)
    expect(contrastRatio(counter.style.color, NAVY)).toBeGreaterThanOrEqual(4.5)
    expect(contrastRatio(counter.style.color, DEEP)).toBeGreaterThanOrEqual(4.5)
    const scope = screen.getByRole('region', { name: /alcance/i })
    for (const name of ['SHORT', 'BOTH']) {
      const label = within(scope).getByText(name)
      expect(Number.parseFloat(label.style.fontSize)).toBeLessThan(18)
      expect(contrastRatio(label.style.color, NAVY)).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(label.style.color, DEEP)).toBeGreaterThanOrEqual(4.5)
    }
  })

  it('keeps Spanish brief presets as distinct desktop targets', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))
    const buttons = ['continuación', 'reversión', 'ruptura'].map((label) => screen.getByRole('button', { name: `Preset: ${label}` }))
    expect(new Set(buttons).size).toBe(3)
    for (const button of buttons) {
      expect(button).toHaveTextContent(button.getAttribute('aria-label').replace('Preset: ', ''))
      const height = Number.parseFloat(button.style.minHeight)
      expect(height).toBeGreaterThanOrEqual(24)
      expect(height).toBeGreaterThanOrEqual(28)
      expect(height).toBeLessThanOrEqual(32)
      expect(Number.parseFloat(button.style.paddingTop)).toBeGreaterThan(0)
      expect(Number.parseFloat(button.style.paddingLeft)).toBeGreaterThan(0)
    }
    expect(buttons[0].parentElement).toHaveStyle({ gap: '6px' })
  })

  it('explains disabled launch requirements', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))
    expect(screen.getByText('Completá el brief de estrategia para iniciar.')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Brief de estrategia'), { target: { value: 'Hypothesis' } })
    expect(screen.queryByText('Completá el brief de estrategia para iniciar.')).not.toBeInTheDocument()
  })

  it('renders a required bounded natural-language input and stores operator text', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))

    const input = screen.getByLabelText('Brief de estrategia')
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
    const input = screen.getByLabelText('Brief de estrategia')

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

    expect(screen.getByLabelText('Brief de estrategia')).toHaveValue('')
    expect(screen.getByText(`0/${4000}`)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Lanzar búsqueda' })).toBeDisabled()
  })
})

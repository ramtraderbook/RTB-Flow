import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { DEFAULT_CONFIG, useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
beforeEach(() => {
  useGeneratorStore.setState({ ...initial, config: { ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm } } }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
})
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('exposes classic exploration explicitly with seven initially disabled features', () => {
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  expect(screen.getByLabelText('Milestone')).toBeChecked()
  expect(screen.queryByLabelText('Progreso exploratorio')).not.toBeInTheDocument()
  fireEvent.click(screen.getByLabelText('Exploración clásica experimental'))
  for (const label of ['Progreso exploratorio', 'Memoria por evidencia', 'Planificador de hipótesis', 'Borrador estructurado', 'Crítico causal', 'Registro de investigación', 'Panel de calidad']) {
    expect(screen.getByLabelText(label)).not.toBeChecked()
  }
  expect(screen.queryByText(/unified_cli_v1/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByLabelText('Planificador de hipótesis'))
  expect(screen.getByLabelText('Planificador de hipótesis')).toBeChecked()
  expect(screen.getByText(/Planificador: separate/)).toBeInTheDocument()
})

it('offers embedded planning and the advisory LLM critic only when they can run', () => {
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  fireEvent.click(screen.getByLabelText('Exploración clásica experimental'))
  fireEvent.click(screen.getByLabelText('Planificador de hipótesis'))
  const mode = screen.getByRole('combobox', { name: 'Modo del planificador' })
  expect(screen.getByRole('option', { name: /embedded/ })).toBeDisabled()
  fireEvent.click(screen.getByLabelText('Borrador estructurado'))
  expect(screen.getByRole('option', { name: /embedded/ })).not.toBeDisabled()
  fireEvent.change(mode, { target: { value: 'embedded' } })
  expect(useGeneratorStore.getState().config.llm.planner_mode).toBe('embedded')
  expect(screen.queryByText('Planificador: embedded (ficha y estrategia en una sola respuesta).')).not.toBeInTheDocument()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Modo del planificador' }))
  expect(screen.getByText(/ficha y estrategia en una sola respuesta/)).toBeInTheDocument()
  expect(screen.getByRole('tooltip')).toHaveTextContent('Planificador: embedded (ficha y estrategia en una sola respuesta).')
  expect(screen.queryByLabelText(/Crítico LLM consultivo/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByLabelText('Crítico causal'))
  const critic = screen.getByLabelText(/Crítico LLM consultivo/)
  expect(critic).not.toBeChecked()
  fireEvent.click(critic)
  expect(useGeneratorStore.getState().config.llm.critic_llm).toBe(true)
  act(() => useGeneratorStore.getState().setLLMConfig({ provider: 'anthropic' }))
  expect(critic).toBeEnabled()
  expect(critic).toBeChecked()
  act(() => useGeneratorStore.getState().setLLMConfig({ provider: 'opencode_zen' }))
  expect(screen.getByLabelText(/Crítico LLM consultivo/)).toBeDisabled()
  expect(screen.getByLabelText(/Crítico LLM consultivo/)).not.toBeChecked()
})

it('clears hidden choices when their dependency is turned off', () => {
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  fireEvent.click(screen.getByLabelText('Exploración clásica experimental'))
  fireEvent.click(screen.getByLabelText('Planificador de hipótesis'))
  fireEvent.click(screen.getByLabelText('Borrador estructurado'))
  fireEvent.change(screen.getByRole('combobox', { name: 'Modo del planificador' }), { target: { value: 'embedded' } })
  fireEvent.click(screen.getByLabelText('Borrador estructurado'))
  expect(useGeneratorStore.getState().config.llm.planner_mode).toBe('separate')
  fireEvent.click(screen.getByLabelText('Crítico causal'))
  fireEvent.click(screen.getByLabelText(/Crítico LLM consultivo/))
  fireEvent.click(screen.getByLabelText('Crítico causal'))
  expect(useGeneratorStore.getState().config.llm.critic_llm).toBe(false)
  fireEvent.click(screen.getByLabelText('Crítico causal'))
  expect(screen.getByLabelText(/Crítico LLM consultivo/)).not.toBeChecked()
})

it('gives the planner mode select its own accessible name', () => {
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  fireEvent.click(screen.getByLabelText('Exploración clásica experimental'))
  fireEvent.click(screen.getByLabelText('Planificador de hipótesis'))
  expect(screen.getByRole('combobox', { name: 'Modo del planificador' })).toBeInTheDocument()
  expect(screen.getAllByLabelText('Borrador estructurado')).toHaveLength(1)
})

import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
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
  expect(screen.getByText(/separate/)).toBeInTheDocument()
})

import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { DEFAULT_CONFIG, buildLLMRunBody, useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
beforeEach(() => {
  useGeneratorStore.setState({ ...initial, config: { ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm } } }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
})
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

// S1 (A/B winner): v2 is on by default in both lanes and can be turned off in either.
it('offers v2 checked by default in milestone and classic and sends it only while checked', () => {
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  const label = 'Prompt de sistema v2 (sin claims de rentabilidad)'
  expect(screen.getByLabelText(label)).toBeChecked()
  expect(buildLLMRunBody(useGeneratorStore.getState().config).generator_features).toEqual({ system_prompt_v2_v1: true })
  fireEvent.click(screen.getByLabelText(label))
  expect(buildLLMRunBody(useGeneratorStore.getState().config)).not.toHaveProperty('generator_features')
  fireEvent.click(screen.getByLabelText(label))
  fireEvent.click(screen.getByLabelText('Exploración clásica experimental'))
  expect(screen.getByLabelText(label)).toBeChecked()
  expect(buildLLMRunBody(useGeneratorStore.getState().config).generator_features).toEqual({ system_prompt_v2_v1: true })
  fireEvent.click(screen.getByLabelText(label))
  expect(buildLLMRunBody(useGeneratorStore.getState().config)).not.toHaveProperty('generator_features')
})

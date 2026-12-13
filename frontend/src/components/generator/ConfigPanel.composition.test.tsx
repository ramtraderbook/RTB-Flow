import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { DEFAULT_CONFIG, useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('sends composition in preflight only while enabled', async () => {
  useGeneratorStore.setState({ ...initial, config: structuredClone(DEFAULT_CONFIG) }, true)
  const fetchMock = vi.fn(async (_url: string, _init: { body: string }) => ({ ok: true, json: async () => ({ ready: true }) }))
  vi.stubGlobal('fetch', fetchMock)
  render(<ConfigPanel mode="llm" />)
  fireEvent.click(screen.getByLabelText('Composición obligatoria (operador)'))
  fireEvent.click(screen.getByLabelText('technical'))
  fireEvent.change(screen.getByLabelText('Patrones requeridos'), { target: { value: ' rsi_* \n\n'  } })
  fireEvent.change(screen.getByLabelText('Patrones prohibidos'), { target: { value: '\n *vwap* \n'  } })
  const check = screen.getByRole('button', { name: 'Comprobar requisitos' })
  fireEvent.click(check)
  await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/llm/preflight'))).toHaveLength(1))
  let requests = fetchMock.mock.calls.filter(([url]) => String(url).includes('/llm/preflight'))
  expect(JSON.parse(requests[0][1].body).run_config.composition).toEqual({ required_modules: ['technical'], required_indicator_patterns: ['rsi_*'], forbidden_indicator_patterns: ['*vwap*'] })
  await waitFor(() => expect(check).not.toBeDisabled())
  fireEvent.click(screen.getByLabelText('Composición obligatoria (operador)'))
  fireEvent.click(check)
  await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/llm/preflight'))).toHaveLength(2))
  requests = fetchMock.mock.calls.filter(([url]) => String(url).includes('/llm/preflight'))
  expect(JSON.parse(requests[1][1].body).run_config).not.toHaveProperty('composition')
})

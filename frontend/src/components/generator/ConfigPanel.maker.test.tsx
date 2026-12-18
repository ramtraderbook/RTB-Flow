import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { DEFAULT_CONFIG, buildLLMRunBody, useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it.each(['auto', 'llm'] as const)('selects maker for %s and omits the option for MARKET', async mode => {
  const fetcher = vi.fn(async (_url: string, _init?: RequestInit) => ({ ok: true, json: async () => ({ run_id: 'test' }) }))
  vi.stubGlobal('fetch', fetcher)
  useGeneratorStore.setState({ config: { ...DEFAULT_CONFIG, notification_sound_enabled: false }, status: 'idle', loading: false })
  render(<ConfigPanel mode={mode} />)
  const selector = screen.getByLabelText('Ejecución de órdenes')
  expect(selector).toHaveValue('market')
  fireEvent.change(selector, { target: { value: 'limit' } })
  const offset = screen.getByRole('spinbutton', { name: /Distancia de entrada/ })
  const timeout = screen.getByRole('spinbutton', { name: /Espera máxima/ })
  const tp = screen.getByRole('combobox', { name: /Orden de take profit/ })
  expect(offset).toHaveValue(2)
  expect(timeout).toHaveValue(300)
  expect(tp).toHaveValue('limit_post_only')
  fireEvent.change(offset, { target: { value: '1001' } })
  expect(screen.getByRole('alert')).toHaveTextContent('0 a 1000 bps')
  fireEvent.change(offset, { target: { value: '1000' } })
  fireEvent.change(timeout, { target: { value: '0' } })
  expect(screen.getByRole('alert')).toHaveTextContent('segundos enteros positivos')
  fireEvent.change(timeout, { target: { value: '300' } })
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  fireEvent.change(tp, { target: { value: 'limit' } })
  const execution = { entry_order: 'limit', entry_offset_bps: 1000, entry_timeout_seconds: 300, tp_order: 'limit' }
  if (mode === 'auto') {
    fireEvent.click(screen.getByRole('button', { name: 'Lanzar búsqueda AUTO' }))
    await waitFor(() => expect(fetcher.mock.calls.find(([url]) => url === '/api/generator/run')).toBeDefined())
    expect(JSON.parse(fetcher.mock.calls.find(([url]) => url === '/api/generator/run')![1]!.body as string).execution).toEqual(execution)
  } else {
    const config = useGeneratorStore.getState().config
    for (const launch_lane of ['classic', 'milestone'] as const) {
      expect(buildLLMRunBody({ ...config, llm: { ...config.llm, launch_lane } }).run_config).toMatchObject({ execution })
    }
    fireEvent.change(selector, { target: { value: 'market' } })
    expect(buildLLMRunBody(useGeneratorStore.getState().config).run_config).not.toHaveProperty('execution')
  }
})

it('restores the AUTO MARKET defaults without storing or posting execution', async () => {
  const fetcher = vi.fn(async (_url: string, _init?: RequestInit) => ({ ok: true, json: async () => ({ run_id: 'test' }) }))
  vi.stubGlobal('fetch', fetcher)
  render(<ConfigPanel mode="auto" />)
  const selector = screen.getByLabelText('Ejecución de órdenes')
  fireEvent.change(selector, { target: { value: 'limit' } })
  expect(selector).toHaveValue('limit')
  fireEvent.click(screen.getByRole('button', { name: 'Restablecer valores iniciales' }))
  expect(selector).toHaveValue('market')
  expect(useGeneratorStore.getState().config).not.toHaveProperty('execution')
  fireEvent.click(screen.getByRole('button', { name: 'Lanzar búsqueda AUTO' }))
  await waitFor(() => expect(fetcher.mock.calls.find(([url]) => url === '/api/generator/run')).toBeDefined())
  expect(JSON.parse(fetcher.mock.calls.find(([url]) => url === '/api/generator/run')![1]!.body as string)).not.toHaveProperty('execution')
})

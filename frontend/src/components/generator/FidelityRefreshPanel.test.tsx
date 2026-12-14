import { afterEach, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { LLMLaunchPreflight } from './LaunchReadiness'
import ConfigPanel from './ConfigPanel'
import { DEFAULT_CONFIG, buildLLMRunBody } from '../../hooks/useGenerator'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('offers a refresh, shows progress, and rechecks preflight only after ready', async () => {
  const check = vi.fn()
  useGeneratorStore.setState({ llmPreflight: { ready: false, fidelity: { status: 'missing_or_stale' }, cost: {} } as any, preflightLLMRun: check })
  let polls = 0
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => ({ ok: true, json: async () => init?.method === 'POST' ? { status: 'running' } : { status: ++polls === 1 ? 'ready' : 'running' } }))
  vi.stubGlobal('fetch', fetcher)
  render(<LLMLaunchPreflight />)
  expect(screen.getByText('Verificación de fidelidad pendiente')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Ejecutar verificación (~15 min)' }))
  expect(await screen.findByText(/Verificación de fidelidad en curso/)).toBeInTheDocument()
  await waitFor(() => expect(check).toHaveBeenCalled(), { timeout: 5000 })
  expect(fetcher.mock.calls[0][0]).toBe('/api/generator/fidelity-gates')
  expect(fetcher.mock.calls[0][1]).toEqual({ method: 'POST' })
})

it('enables launch only after a ready preflight without changing the request body', () => {
  const config = { ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm, strategy_brief: 'Scalping' } }
  useGeneratorStore.setState({ config, llmPreflight: { ready: false, fidelity: { status: 'missing_or_stale' }, cost: {} } as any })
  const body = buildLLMRunBody(config)
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  expect(screen.getByRole('button', { name: 'Lanzar búsqueda' })).toBeDisabled()
  useGeneratorStore.setState({ llmPreflight: { ready: true, fidelity: { status: 'ready' }, cost: {} } as any })
  return waitFor(() => {
    expect(screen.getByRole('button', { name: 'Lanzar búsqueda' })).toBeEnabled()
    expect(buildLLMRunBody(useGeneratorStore.getState().config)).toEqual(body)
  })
})

it.each(['classic', 'milestone'] as const)('keeps %s launch ready on sound toggle but invalidates a run edit', async (lane) => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  const config = { ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm, launch_lane: lane, strategy_brief: 'Scalping' } }
  useGeneratorStore.setState({ config, llmPreflight: { ready: true, fidelity: { status: 'ready' }, cost: {} } as any })
  render(<ConfigPanel mode="llm" />)
  await waitFor(() => expect(screen.getByRole('button', { name: 'Lanzar búsqueda' })).toBeEnabled())
  act(() => useGeneratorStore.getState().setConfig({ notification_sound_enabled: !config.notification_sound_enabled }))
  expect(screen.getByRole('button', { name: 'Lanzar búsqueda' })).toBeEnabled()
  act(() => useGeneratorStore.getState().setLLMConfig({ max_iterations: config.llm.max_iterations + 1 }))
  expect(screen.getByRole('button', { name: 'Lanzar búsqueda' })).toBeEnabled()
  expect(useGeneratorStore.getState().llmPreflight).toBeNull()
})

it('continues polling after a request edit and rechecks the edited request', async () => {
  const config = { ...DEFAULT_CONFIG, notification_sound_enabled: false, llm: { ...DEFAULT_CONFIG.llm, strategy_brief: 'Scalping' } }
  let finish = false
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => ({ ok: true, json: async () => {
    if (url.includes('/llm/preflight')) return { ready: true, fidelity: { status: 'ready' }, cost: {} }
    if (url.includes('/fidelity-gates')) return init?.method === 'POST' ? { status: 'running' } : { status: finish ? 'ready' : 'running' }
    return {}
  } }))
  vi.stubGlobal('fetch', fetcher)
  useGeneratorStore.setState({ config, llmPreflight: { ready: false, fidelity: { status: 'missing_or_stale' }, cost: {} } as any, preflightLLMRun: initial.preflightLLMRun })
  render(<ConfigPanel mode="llm" />)
  fireEvent.click(screen.getByRole('button', { name: 'Ejecutar verificación (~15 min)' }))
  await screen.findByText(/Verificación de fidelidad en curso/)
  act(() => useGeneratorStore.getState().setLLMConfig({ max_iterations: config.llm.max_iterations + 1 }))
  expect(screen.getByText(/Verificación de fidelidad en curso/)).toBeInTheDocument()
  finish = true
  await waitFor(() => expect(fetcher.mock.calls.some(([url]) => url.includes('/llm/preflight'))).toBe(true), { timeout: 5000 })
  const preflight = fetcher.mock.calls.find(([url]) => url.includes('/llm/preflight'))!
  expect(JSON.parse(preflight[1]!.body as string).run_config.max_iterations).toBe(config.llm.max_iterations + 1)
  await waitFor(() => expect(screen.getByRole('button', { name: 'Lanzar búsqueda' })).toBeEnabled())
})

it('keeps the Spanish refresh failure visible after a request edit', async () => {
  const config = { ...DEFAULT_CONFIG, notification_sound_enabled: false, llm: { ...DEFAULT_CONFIG.llm, strategy_brief: 'Scalping' } }
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false })))
  useGeneratorStore.setState({ config, llmPreflight: { ready: false, fidelity: { status: 'missing_or_stale' }, cost: {} } as any })
  render(<ConfigPanel mode="llm" />)
  fireEvent.click(screen.getByRole('button', { name: 'Ejecutar verificación (~15 min)' }))
  await screen.findByText(/La verificación de fidelidad falló/)
  act(() => useGeneratorStore.getState().setLLMConfig({ max_iterations: config.llm.max_iterations + 1 }))
  expect(screen.getByText(/La verificación de fidelidad falló/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Lanzar búsqueda' })).toBeDisabled()
})

it('shows the coordinator binding failure from preflight readiness', () => {
  const message = 'No se pudo inicializar la validación milestone; revisá el registro del servidor.'
  useGeneratorStore.setState({ llmPreflight: { ready: false, fidelity: { status: 'ready' }, launch: { milestone_configured: false, coordinator_message: message, config_errors: [] }, cost: {} } as any })
  render(<LLMLaunchPreflight />)
  expect(screen.getByText(message)).toBeInTheDocument()
})

it('keeps launch blocked after editing a missing-evidence report', async () => {
  const config = { ...DEFAULT_CONFIG, llm: { ...DEFAULT_CONFIG.llm, strategy_brief: 'Scalping' } }
  useGeneratorStore.setState({ config, llmPreflight: { ready: false, fidelity: { status: 'missing_or_stale' }, cost: {} } as any })
  render(<ConfigPanel mode="llm" />)
  await waitFor(() => expect(screen.getByRole('button', { name: 'Lanzar búsqueda' })).toBeDisabled())
  act(() => useGeneratorStore.getState().setLLMConfig({ strategy_brief: 'Nuevo brief' }))
  expect(useGeneratorStore.getState().llmPreflight).toBeNull()
  expect(screen.getByRole('button', { name: 'Lanzar búsqueda' })).toBeDisabled()
})

it('discards an old preflight response after editing the request', async () => {
  let finish!: (value: any) => void
  vi.stubGlobal('fetch', vi.fn(() => new Promise(resolve => { finish = resolve })))
  useGeneratorStore.setState({ config: DEFAULT_CONFIG, preflightLLMRun: initial.preflightLLMRun })
  const pending = useGeneratorStore.getState().preflightLLMRun()
  act(() => useGeneratorStore.getState().setConfig({ date_from: '2026-03-01' }))
  finish({ ok: true, json: async () => ({ ready: false, fidelity: { status: 'missing_or_stale' } }) })
  await pending
  expect(useGeneratorStore.getState().llmPreflight).toBeNull()
})

it('shows a clear failure and allows retry', () => {
  useGeneratorStore.setState({ llmPreflight: { ready: false, fidelity: { status: 'failed' }, cost: {} } as any })
  render(<LLMLaunchPreflight />)
  expect(screen.getByText(/La verificación de fidelidad falló/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Ejecutar verificación (~15 min)' })).toBeEnabled()
})

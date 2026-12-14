import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { DEFAULT_CONFIG, buildLLMRunBody, useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
beforeEach(() => {
  useGeneratorStore.setState({ ...initial, config: { ...DEFAULT_CONFIG,
    llm: { ...DEFAULT_CONFIG.llm } } }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
})
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it.each(['milestone', 'classic'])('sends the OI exclusion only while enabled in %s', (lane) => {
  useGeneratorStore.getState().setLLMConfig({ launch_lane: lane })
  render(<ConfigPanel mode="llm" />)
  const before = buildLLMRunBody(useGeneratorStore.getState().config)
  const toggle = screen.getByRole('checkbox', { name: 'Excluir indicadores de Open Interest (OI)' })
  expect(screen.getByText('Útil para rangos largos: el OI histórico solo está disponible desde el 15/11/2026')).toBeInTheDocument()
  fireEvent.click(toggle)
  expect(buildLLMRunBody(useGeneratorStore.getState().config).run_config.indicator_filters).toHaveProperty('exclude_families', ['oi'])
  fireEvent.click(toggle)
  expect(buildLLMRunBody(useGeneratorStore.getState().config)).toEqual(before)
})

it('exposes activity controls on the LLM panel and converts percentage into the request fraction', () => {
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  const input = screen.getByRole('textbox', { name: 'Tramos activos mínimos %' })
  expect(input).toHaveValue('30')
  fireEvent.change(input, { target: { value: '60' } })
  expect(buildLLMRunBody(useGeneratorStore.getState().config).run_config.screening_gates.min_active_bucket_pct).toBe(0.6)
  expect(screen.getByRole('button', { name: 'Comprobar requisitos' })).toBeInTheDocument()
})

it.each(['llm', 'auto'] as const)('ubica la ayuda del piso PF junto a la advertencia en %s', (mode) => {
  render(<ConfigPanel mode={mode} />)
  const trigger = screen.getByRole('button', { name: 'Ayuda: Piso PF del Cribado' })
  expect(trigger.parentElement).toHaveTextContent('Solo prefiltra hacia Replay; nunca aprueba.')
})

it('sends an optional experimental PF floor only while filled', () => {
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  const floor = screen.getByRole('textbox', { name: 'Piso PF del Cribado (solo experimentos)' })
  expect(floor).toHaveValue('')
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Piso PF del Cribado' }))
  expect(screen.getByText(/solo permite que las casi-candidatas lleguen al Replay/i)).toHaveTextContent(/nunca aprueba/i)
  expect(screen.getByText(/solo permite que las casi-candidatas lleguen al Replay/i)).toHaveTextContent(/PF del Replay.*mínimo de fitness/i)
  expect(buildLLMRunBody(useGeneratorStore.getState().config).run_config.screening_gates).not.toHaveProperty('prefilter_min_pf')
  fireEvent.change(floor, { target: { value: '0.85' } })
  expect(buildLLMRunBody(useGeneratorStore.getState().config).run_config.screening_gates).toHaveProperty('prefilter_min_pf', 0.85)
  fireEvent.change(floor, { target: { value: '' } })
  expect(buildLLMRunBody(useGeneratorStore.getState().config).run_config.screening_gates).not.toHaveProperty('prefilter_min_pf')
})

it('rounds displayed percentages and stores an integer floor', () => {
  useGeneratorStore.setState({ config: { ...DEFAULT_CONFIG, screening_gates: { ...DEFAULT_CONFIG.screening_gates, min_active_bucket_pct: 0.07 } } })
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  expect(screen.getByRole('textbox', { name: 'Tramos activos mínimos %' })).toHaveValue('7')
  expect(useGeneratorStore.getState().config.screening_gates.min_active_bucket_pct).toBe(0.07)
  const floor = screen.getByRole('textbox', { name: 'Piso automático de operaciones' })
  expect(floor).toHaveAttribute('step', '1')
  fireEvent.change(floor, { target: { value: '5.9' } })
  expect(Number.isInteger(useGeneratorStore.getState().config.screening_gates.min_trades_floor)).toBe(true)
})

it('shows the bound, components and budget warning in European format', async () => {
  const fetch = vi.fn(async (url: string) => ({ ok: true, json: async () => url.endsWith('/llm/preflight')
    ? { ready: true, cache: { ready: true }, provider: { configured: true, model_available: true, model: 'test' },
      cost: { max_budget_usd: 5, upper_bound_usd: 1234.5, breakdown: { designer: 1000, planner: 200, repair: 30, critic: 4.5 },
        cap_below_bound: true, message: 'El presupuesto es inferior al límite estimado.' } } : {} }))
  vi.stubGlobal('fetch', fetch)
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  fireEvent.click(screen.getByRole('button', { name: 'Comprobar requisitos' }))
  expect(await screen.findByText(/1\.234,50/)).toBeInTheDocument()
  expect(screen.getByText(/El presupuesto es inferior/)).toBeInTheDocument()
  expect(screen.getByText(/Planner/)).toBeInTheDocument()
  const fullLimits = 'No cubre cargos que el proveedor no informa ni cambios de precio posteriores a la fecha del catálogo. No garantiza un límite de gasto.'
  expect(screen.queryByText(fullLimits)).not.toBeInTheDocument()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Límites de precios' }))
  expect(screen.getByText(/no informa/)).toBeInTheDocument()
  expect(screen.getByRole('tooltip')).toHaveTextContent(fullLimits)
})

it('shows realistic estimate first and theoretical worst case without a warning when only that exceeds the cap', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => url.endsWith('/llm/preflight')
    ? { ready: true, cache: { ready: true }, provider: { configured: true, model_available: true },
      cost: { max_budget_usd: 5, realistic_estimate_usd: 1.25, worst_case_usd: 1234.5,
        upper_bound_usd: 1234.5, cap_below_bound: false } } : {} })))
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  fireEvent.click(screen.getByRole('button', { name: 'Comprobar requisitos' }))
  expect(await screen.findByText(/Estimación realista.*1,25/)).toBeInTheDocument()
  const fullWorst = 'En el peor caso teórico $1.234,50; la reserva en ejecución corta antes de pasar el tope.'
  expect(screen.queryByText(fullWorst)).not.toBeInTheDocument()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Peor caso teórico' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent(fullWorst)
  expect(screen.getByText(/peor caso teórico.*1\.234,50/)).toBeInTheDocument()
  expect(screen.getByText(/reserva en ejecución corta antes de pasar el tope/)).toBeInTheDocument()
  expect(screen.queryByText(/presupuesto configurado es inferior/i)).not.toBeInTheDocument()
})

it('conserva el límite de tarifa superior en la ayuda', () => {
  useGeneratorStore.setState({ llmPreflight: { ready: true, cost: { upper_bound_usd: 1, tier_pricing_known: false } } })
  render(<ConfigPanel mode="llm" />)
  const text = 'La tarifa superior no está documentada para algún modelo; se usa su tarifa base.'
  expect(screen.queryByText(text)).not.toBeInTheDocument()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Tarifa superior' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent(text)
})

it('shows excluded feed families and missing days without starting a run', async () => {
  const fetch = vi.fn(async (url: string) => ({ ok: true, json: async () => url.endsWith('/llm/preflight')
    ? { ready: true, cache: { ready: true }, provider: { configured: true, model_available: true },
      cost: { max_budget_usd: 5 }, excluded_families: {
        oi: { missing_count: 7, first_missing: '2026-03-01', last_missing: '2026-03-20', ranges: [['2026-03-01', '2026-03-02']], ranges_truncated: true, reason: 'faltan datos' },
        liquidations: { missing_count: 1, first_missing: '2026-03-02', last_missing: '2026-03-02', ranges: [['2026-03-02', '2026-03-02']], ranges_truncated: false, reason: 'faltan datos' },
      } } : {} }))
  vi.stubGlobal('fetch', fetch)
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  fireEvent.click(screen.getByRole('button', { name: 'Comprobar requisitos' }))
  expect(await screen.findByText(/OI sin datos en 7 días.*2026-03-01.*2026-03-20.*…/)).toBeInTheDocument()
  expect(screen.getByText(/Liquidaciones sin datos en 1 día.*2026-03-02/)).toBeInTheDocument()
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/llm/milestones'))).toBe(false)
})

it('shows design and out-of-sample validation windows in European format', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => url.endsWith('/llm/preflight')
    ? { ready: true, cache: { ready: true }, provider: { configured: true, model_available: true },
      cost: { max_budget_usd: 5 }, design_window: { date_from: '2026-09-02', date_to: '2026-10-05' },
      holdout_window: { date_from: '2026-10-06', date_to: '2026-10-12' } } : {} })))
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  fireEvent.click(screen.getByRole('button', { name: 'Comprobar requisitos' }))
  expect(await screen.findByText('Diseño: 02-09 → 05-10 · Validación fuera de muestra: 06-10 → 12-10')).toBeInTheDocument()
})

it('requests classic preflight explicitly when classic is selected', async () => {
  const fetch = vi.fn(async (_url: string) => ({ ok: true, json: async () => ({ ready: true,
    cache: { ready: true }, provider: { configured: true, model_available: true }, cost: { max_budget_usd: 5 } }) }))
  vi.stubGlobal('fetch', fetch)
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  fireEvent.click(screen.getByLabelText('Exploración clásica experimental'))
  fireEvent.click(screen.getByRole('button', { name: 'Comprobar requisitos' }))
  await screen.findByText(/Última comprobación/)
  expect(fetch.mock.calls.some(([url]) => String(url).endsWith('/llm/preflight?lane=classic'))).toBe(true)
  expect(screen.queryByText(/Validación fuera de muestra/)).not.toBeInTheDocument()
})

it('announces composition viability errors once in the readiness status', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => url.endsWith('/llm/preflight')
    ? { ready: false, cache: { ready: true }, provider: { configured: true, model_available: true },
      cost: { max_budget_usd: 5 }, launch: { config_errors: ['composition: sin claves compatibles'] } } : {} })))
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  fireEvent.click(screen.getByRole('button', { name: 'Comprobar requisitos' }))
  const diagnostic = await screen.findByText('composition: sin claves compatibles')
  expect(diagnostic).toHaveAttribute('role', 'alert')
  expect(diagnostic.closest('section')).toHaveAttribute('aria-label', 'Requisitos de lanzamiento LLM')
})

it('shows stale fidelity authority as a launch config error', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => url.endsWith('/llm/preflight')
    ? { ready: false, cache: { ready: true }, provider: { configured: true, model_available: true },
      cost: { max_budget_usd: 5 }, launch: { config_errors: ['Fidelity gates summary stale/untested; run scripts/run_fidelity_gates.py'] } } : {} })))
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  fireEvent.click(screen.getByRole('button', { name: 'Comprobar requisitos' }))
  expect(await screen.findByText('Fidelity gates summary stale/untested; run scripts/run_fidelity_gates.py')).toBeInTheDocument()
})

it('shows missing cache days and does not call the milestone launcher when checking requirements', async () => {
  const fetch = vi.fn(async (url: string) => ({ ok: true, json: async () => url.endsWith('/llm/preflight')
    ? { ready: false, cache: { ready: false, missing_dates: ['2026-03-04'] },
      provider: { configured: false, model_available: true }, cost: { max_budget_usd: 5, output_only_upper_usd: 0.5 } }
    : {} }))
  vi.stubGlobal('fetch', fetch)
  render(<ConfigPanel />)
  fireEvent.click(screen.getByText('LLM'))
  fireEvent.click(screen.getByRole('button', { name: 'Comprobar requisitos' }))
  expect(await screen.findByText('Fechas sin cache: 2026-03-04')).toBeInTheDocument()
  expect(screen.getByText(/No es costo total/)).toBeInTheDocument()
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/llm/milestones'))).toBe(false)
})

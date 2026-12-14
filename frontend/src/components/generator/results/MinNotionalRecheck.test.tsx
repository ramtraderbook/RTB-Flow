import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { useGeneratorStore } from '../../../hooks/useGenerator'
import ConfigPanel from '../ConfigPanel'

const initial = useGeneratorStore.getState()
const anyWarning = /Orden base .* USDT < mínimo 100 USDT/
const sizing = () => within(screen.getByRole('region', {name: 'Tamaño de posición'}))
const review = () => within(screen.getByRole('complementary', {name: 'Revisión previa'}))
const launch = () => review().getByRole('button', {name: 'Lanzar búsqueda AUTO'})
function expectWarning(notional: string) {
  const text = `Orden base ${notional} USDT < mínimo 100 USDT`
  expect(sizing().getByText(text, {exact: false})).toBeVisible()
  expect(review().getByText(text, {exact: false})).toBeVisible()
}
function configure(initial_capital: number, leverage: number, overrides: Record<string, unknown> = {}) {
  useGeneratorStore.setState({status: 'idle', loading: false, config: {
    ...initial.config, initial_capital, leverage,
    combinator: {...initial.config.combinator, modules: ['general'], ...overrides},
  }})
}
function enter(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), {target: {value}})
}
beforeEach(() => { vi.stubGlobal('fetch', vi.fn(async () => ({ok: true, json: async () => ({})}))) })
afterEach(() => { cleanup(); vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('caps fixed margin at available capital before multiplying leverage', () => {
  configure(1000, 2, {sizing_mode: 'fixed_usd', fixed_usd_amount: 60})
  render(<ConfigPanel mode="auto" />)
  enter('Capital AUTO', '40')
  expect(launch()).toBeEnabled()
  expectWarning('80')
})

it('caps convergence at 100% of capital before multiplying leverage', () => {
  configure(60, 1, {sizing_mode: 'convergence', base_pct: 50, max_pct: 180})
  render(<ConfigPanel mode="auto" />)
  enter('Base posición AUTO', '150')
  expect(useGeneratorStore.getState().config.combinator.base_pct).toBe(150)
  expect(launch()).toBeEnabled()
  expectWarning('60')
})

it('convergence warns at 99.99 USDT with leverage and clears at 100', () => {
  configure(999.9, 2, {sizing_mode: 'convergence', base_pct: 5})
  render(<ConfigPanel mode="auto" />)
  expectWarning('99,99')
  enter('Capital AUTO', '1.000,00')
  expect(screen.queryAllByText(anyWarning)).toHaveLength(0)
})

it('fixed margin warns at 99.99 USDT with leverage and clears at 100', () => {
  configure(1000, 2, {sizing_mode: 'fixed_usd', fixed_usd_amount: 49.995})
  render(<ConfigPanel mode="auto" />)
  expectWarning('99,99')
  enter('Monto fijo AUTO', '50')
  expect(screen.queryAllByText(anyWarning)).toHaveLength(0)
})

it('launch enablement stays unchanged at 99.99 and 100 and honors existing loading/module gates', () => {
  configure(999.9, 2, {sizing_mode: 'convergence', base_pct: 5})
  render(<ConfigPanel mode="auto" />)
  expect(launch()).toBeEnabled()
  enter('Capital AUTO', '1000')
  expect(launch()).toBeEnabled()
  act(() => useGeneratorStore.setState({loading: true}))
  expect(review().getByRole('button', {name: '...'})).toBeDisabled()
  act(() => useGeneratorStore.setState({loading: false, config: {
    ...useGeneratorStore.getState().config,
    combinator: {...useGeneratorStore.getState().config.combinator, modules: []},
  }}))
  expect(launch()).toBeDisabled()
})

it('does not render a warning in LLM mode despite sub-minimum fixed notional', () => {
  configure(40, 2, {sizing_mode: 'fixed_usd', fixed_usd_amount: 60})
  render(<ConfigPanel mode="llm" />)
  expect(screen.queryAllByText(anyWarning)).toHaveLength(0)
})

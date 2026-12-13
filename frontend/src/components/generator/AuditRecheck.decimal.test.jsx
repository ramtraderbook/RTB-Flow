import { createHash } from 'node:crypto'
import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import ConfigPanel from './ConfigPanel'
import { useGeneratorStore as store } from '../../hooks/useGenerator'

const initial = store.getState()
const config = () => store.getState().config
const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex')
const enter = (el, value) => fireEvent.change(el, { target: { value } })
const diff = (before, after) => {
  if (Object.is(before, after)) return []
  if (before && after && typeof before === 'object' && typeof after === 'object') {
    return [...new Set([...Object.keys(before), ...Object.keys(after)])].flatMap(k => diff(before[k], after[k]))
  }
  return [after]
}
const committed = (mode, c) => mode === 'auto' ? c.taker_fee : c.llm.max_budget_usd
const posted = (mode, payload) => mode === 'auto' ? payload?.taker_fee : payload?.designer?.max_budget_usd
const field = mode => mode === 'auto' ? screen.getByLabelText('Taker fee AUTO') : screen.getByTitle(/Límite de gasto/)
afterEach(() => { cleanup(); vi.unstubAllGlobals(); store.setState(initial, true); localStorage.clear() })

async function open(mode, variant) {
  const seed = structuredClone(initial.config)
  Object.assign(seed, { notification_sound_enabled: false, date_from: '2026-03-01', date_to: '2026-03-10', min_avg_trade_pnl_enabled: true })
  seed.llm.strategy_brief = 'Probe strategy'
  seed.llm.launch_lane = variant === 'classic' ? variant : 'milestone'
  seed.llm.temperature_override = true
  seed.llm.fitness_targets.min_avg_pnl_enabled = true
  if (variant === 'fixed_usd') seed.combinator.sizing_mode = variant
  const requests = []
  vi.stubGlobal('fetch', vi.fn(async (url, opts) => {
    if (opts?.method === 'POST' && /(?:\/run|\/llm\/(?:runs|milestones))$/.test(url)) {
      requests.push(JSON.parse(opts.body))
      return { ok: true, json: async () => ({ run_id: 'mock-run' }) }
    }
    if (url.includes('/llm/preflight')) return { ok: true, json: async () => ({ ready: true, cache: { ready: true }, provider: { configured: true, model_available: true } }) }
    return { ok: true, json: async () => ({}) }
  }))
  let view
  await act(async () => { store.setState({ config: seed }); view = render(<ConfigPanel mode={mode} />) })
  const button = () => screen.getByRole('button', { name: mode === 'llm' ? 'Lanzar búsqueda' : 'Lanzar búsqueda AUTO' })
  const launch = () => act(async () => { fireEvent.click(button()) })
  return { view, requests, button, launch }
}

// Snapshots are the c5fc4fc0 native-number store/POST bytes for these exact inputs.
it.each([
  ['auto', 'convergence', 24, '9f0b7eb032cf0471b91708e6d21a62875d29c4567d065081308d596150264202', '5983f3b07d90396d8130a6503fc0fb05efc727d9e7599671b86ced0cd541ee92'],
  ['auto', 'fixed_usd', 22, 'efc46909836c3a186047a6a0d3cc6c8bca6a4ada7bb2eb31c218e0581f286d30', 'e37ba37631a6b1890426009e39fc5737f3359937e0ba5abd3880d94cc9afdc39'],
  ['llm', 'milestone', 21, '60ffbf551bf7007803448255dbc30b2f657b12bd985deeb484416623bb7f386d', 'e7523e963ff4eb6040c3a3fc4666ad2c4deb68dcabaeb375f394792692ad7c08'],
  ['llm', 'classic', 21, '751fc99a11c6801cd16dfbd6d6760429e13a3c81bb3105b61860b8673f3d12a1', 'e7523e963ff4eb6040c3a3fc4666ad2c4deb68dcabaeb375f394792692ad7c08'],
])('S5: %s %s separator and baseline payload parity', async (mode, variant, count, storeDigest, postDigest) => {
  const { view, requests, launch } = await open(mode, variant)
  const nodes = [...view.container.querySelectorAll('input[type=number],input[inputmode=decimal]')]
  const decimalCount = nodes.filter(el => el.inputMode === 'decimal').length
  if (decimalCount) expect(decimalCount).toBe(count)
  for (const el of nodes.filter(el => !el.disabled)) {
    const before = config()
    const start = Number(el.value.replace(',', '.'))
    const upper = el.max === '' ? Infinity : +el.max
    const lower = el.min === '' ? -Infinity : +el.min
    const delta = Number(el.step) >= 1 ? 1.25 : 0.125
    const probe = Math.min(upper, start + delta) === start ? Math.max(lower, start - delta) : Math.min(upper, start + delta)
    const raw = Number(probe.toFixed(7)).toString()
    enter(el, raw)
    fireEvent.blur(el)
    const dot = config()
    expect(diff(before, dot).every(Number.isFinite)).toBe(true)
    if (el.inputMode === 'decimal' && raw.includes('.')) {
      expect(el.value).not.toContain('.')
      act(() => store.setState({ config: before }))
      enter(el, raw.replace('.', ','))
      fireEvent.blur(el)
      expect(config()).toEqual(dot)
    }
  }
  await launch()
  expect(requests).toHaveLength(1)
  const observed = [digest(config()), digest(requests[0])]
  console.log('S5 PARITY', mode, variant, 'locale controls:', decimalCount, 'SHA256 config/POST:', observed.join(' '))
  expect(observed).toEqual([storeDigest, postDigest])
})

it.each([['auto','1e-3',0.001], ['llm','1.1e0',1.1]])('S5: %s scientific value survives actual store launch', async (mode, raw, expected) => {
  const { requests, launch } = await open(mode)
  enter(field(mode), raw)
  fireEvent.blur(field(mode))
  await launch()
  const observed = [committed(mode, config()), posted(mode, requests[0])]
  console.log('S5 SCIENTIFIC', mode, raw, JSON.stringify(observed))
  expect(requests).toHaveLength(1)
  expect(observed).toEqual([expected, expected])
})

it('S5: European grouped amount reaches AUTO capital as a Number', async () => {
  const { requests, launch } = await open('auto')
  const input = screen.getByLabelText('Capital AUTO')
  enter(input, '1.000,5')
  fireEvent.blur(input)
  await launch()
  console.log('S5 GROUPED', input.value, JSON.stringify([config().initial_capital, requests[0]?.initial_capital]))
  expect([config().initial_capital, requests[0]?.initial_capital]).toEqual([1000.5, 1000.5])
})

it.each([['auto','1e-3',0.001], ['llm','1.1e0',1.1]])('S5: %s real focus transfer restores invalid draft before launch', async (mode, valid, expected) => {
  const { requests, button } = await open(mode)
  const user = userEvent.setup()
  const input = field(mode)
  await user.click(input)
  enter(input, valid)
  enter(input, '1,2,3')
  expect(input).toHaveAttribute('aria-invalid', 'true')
  expect(input.validationMessage).toBe('Valor inválido')
  expect(committed(mode, config())).toBe(expected)
  await user.click(button())
  const sent = posted(mode, requests[0])
  console.log('S5 MALFORMED', mode, 'display:', input.value, 'POST:', sent)
  expect(input).not.toHaveAttribute('aria-invalid')
  expect(input.validationMessage).toBe('')
  expect(requests).toHaveLength(1)
  expect(sent).toBe(expected)
  expect(Number(input.value.replace(',', '.'))).toBe(sent)
})

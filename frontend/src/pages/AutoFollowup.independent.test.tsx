import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import GeneratorPage from './GeneratorPage'
import AutoResults from "../components/generator/results/AutoResults"
import LLMResultsPanel from '../components/generator/LLMResultsPanel'
import { useGeneratorStore } from '../hooks/useGenerator'

const initial = useGeneratorStore.getInitialState()
const get = useGeneratorStore.getState
const AUTO = 'gen_1797202612593745300'
const OLD = 'llm_old_failed'
const LLMS = `/api/generator/llm/runs`
const ROOT = `/api/generator`
const oldMilestone = { active: false, run_id: OLD, run_type: 'milestone', status: 'FAILED', milestone_state: 'FAILED' }
const oldClassic = { run_id: OLD, run_type: 'llm', lane: 'classic', status: 'failed' }
const noLlm = { active: false, run_id: null, status: null }
const ok = (payload: unknown) => ({ ok: true, status: 200, json: async () => payload })
const absent = { ok: false, status: 404 }
const idle = { status: 'idle' }
const postAuto = { run_id: AUTO, status: 'started', mode: 'nautilus_auto', total_strategies: 10 }
const defer = () => {
  let release!: (response: ReturnType<typeof ok>) => void
  const promise = new Promise<ReturnType<typeof ok>>(resolve => { release = resolve })
  return { promise, deliver: (body: unknown) => act(async () => { release(ok(body)); await promise }) }
}
const api = (routes: Record<string, unknown> = {}) => {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const path = String(url)
    const full = `${init?.method ?? 'GET'} ${path}`
    if (full in routes) return Promise.resolve(routes[full]).then(ok)
    if (path === `${LLMS}/active`) return ok(noLlm)
    if (path === `${ROOT}/status`) return ok(idle)
    if (path === `${ROOT}/data-range`) return ok({})
    if (path === `${ROOT}/llm/providers`) return ok({ providers: [] })
    if (path.startsWith(`${ROOT}/llm/models?`)) return ok({ models: [] })
    if (path.endsWith('/capabilities')) return ok({ milestone: false, quality_dashboard: false })
    if (/\/(runs\?limit=20|iterations(?:\?.*)?|top\?limit=5)$/.test(path)) return ok([])
    if (path === `${ROOT}/llm/milestones/${OLD}`) return ok({ run_id: OLD, state: 'FAILED', shortlist: [] })
    if (path.includes('/llm/milestones/')) return ok({ state: 'GENERATING', shortlist: [] })
    if (path.startsWith(LLMS + '/') && path.endsWith('/status')) return ok({ status: 'in_progress' })
    return absent
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}
const mount = async (tab = 'launch') => {
  await act(async () => { render(<MemoryRouter initialEntries={[`/?tab=${tab}`]}><GeneratorPage /></MemoryRouter>) })
}
const goto = (name: string) => fireEvent.click(screen.getByRole('tab', { name }))
const live = () => within(screen.getByRole('region', { name: 'Estado de la corrida' }))
const checkLive = (mode: 'AUTO' | 'LLM', id: string) => {
  expect(screen.getByRole('button', { name: mode, pressed: true })).toBeVisible()
  expect(live().getByText(id, { exact: true })).toBeVisible()
}
const launchAuto = async () => {
  fireEvent.click(screen.getByRole('button', { name: 'AUTO', exact: true }))
  const button = screen.getByRole('button', { name: 'Lanzar búsqueda AUTO' })
  expect(button).toBeEnabled()
  await act(async () => { fireEvent.click(button) })
}

beforeEach(() => {
  useGeneratorStore.setState({ ...initial, config: { ...initial.config, notification_sound_enabled: false }, notificationSoundEnabled: false }, true)
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

// S4: mounts the actual page; every UI panel and store action is real, only HTTP is stubbed.
it.each(['active → POST → history', 'history → POST → active', 'POST → active → history'])(
  'S4 failed milestone ordering: %s', async order => {
    const active = defer(), history = defer()
    const fetch = api({
      [`POST ${ROOT}/run`]: postAuto,
      [`GET ${LLMS}/active`]: active.promise.then(r => r.json()),
      [`GET ${LLMS}?limit=20`]: history.promise.then(r => r.json()),
    })
    await mount()
    for (const step of order.split(' → ')) {
      if (step === 'active') await active.deliver(oldMilestone)
      if (step === 'history') await history.deliver([{ ...oldMilestone, run_type: 'llm', lane: 'milestone' }])
      if (step === 'POST') { await launchAuto(); goto('En vivo'); checkLive('AUTO', AUTO) }
    }
    const post = fetch.mock.calls.find(([url, opts]) => url === `${ROOT}/run` && opts?.method === 'POST')
    expect(JSON.parse(String(post?.[1]?.body)).mode).toBe('auto')
    expect(get().llmHistory[0].run_id).toBe(OLD)
    checkLive('AUTO', AUTO)
  },
)

it('S4 delayed general idle status cannot clear AUTO launched after that status request', async () => {
  const general = defer(), history = defer()
  const fetch = api({
    [`POST ${ROOT}/run`]: postAuto,
    [`GET ${ROOT}/status`]: general.promise.then(r => r.json()),
    [`GET ${LLMS}?limit=20`]: history.promise.then(r => r.json()),
  })
  await mount()
  expect(fetch).toHaveBeenCalledWith(`${ROOT}/status`)
  await launchAuto()
  goto('En vivo')
  checkLive('AUTO', AUTO)
  await history.deliver([oldClassic])
  await general.deliver(idle)
  checkLive('AUTO', AUTO)
})

it('S4 inactive LLM without an id still allows fresh same-AUTO status to supply its real counters', async () => {
  const active = defer(), history = defer()
  const progress = { run_id: AUTO, status: 'in_progress', run_type: 'auto', tested: 3, total_strategies: 10, passed: 1, failed: 2 }
  api({
    [`POST ${ROOT}/run`]: postAuto,
    [`GET ${LLMS}/active`]: active.promise.then(r => r.json()),
    [`GET ${ROOT}/status`]: { status: 'running', progress },
    [`GET ${LLMS}?limit=20`]: history.promise.then(r => r.json()),
  })
  await mount()
  await launchAuto()
  goto('En vivo')
  await active.deliver(noLlm)
  await history.deliver([oldClassic])
  checkLive('AUTO', AUTO)
  expect(screen.getByText('3 de 10 estrategias · 30%')).toBeVisible()
})

it.each([['classic', 'llm', LLMS], ['milestone', 'milestone', `${ROOT}/llm/milestones`]] as const)(
  'LLM %s launch still routes POST, selects the run and displays it', async (lane, type, endpoint) => {
    const id = `llm_launch_${lane}`
    get().setLLMConfig({ launch_lane: lane, strategy_brief: 'Probe: order flow reversal after a sweep.' })
    const fetch = api({
      [`POST ${ROOT}/llm/preflight${lane === 'classic' ? '?lane=classic' : ''}`]: { ready: true, cache: { ready: true }, provider: { configured: true, model_available: true } },
      [`POST ${endpoint}`]: { run_id: id },
    })
    await mount()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Lanzar búsqueda', exact: true })) })
    goto('En vivo')
    const request = fetch.mock.calls.find(([url, opts]) => url === endpoint && opts?.method === 'POST')
    expect(JSON.parse(String(request?.[1]?.body)).strategy_brief).toBe('Probe: order flow reversal after a sweep.')
    expect(get()).toMatchObject({ runId: id, selectedRunId: id, runType: type, status: 'generating' })
    checkLive('LLM', id)
  },
)

it('LLM selection from Historial still opens the classic run', async () => {
  const row = { ...oldClassic, run_id: 'llm_from_history', status: 'completed' }
  const fetch = api({ [`GET ${LLMS}?limit=20`]: [row], [`GET ${LLMS}/${row.run_id}/status`]: { status: 'completed' } })
  await mount('history')
  fireEvent.click(within(screen.getByRole('tabpanel')).getByRole('button', { name: 'LLM', exact: true }))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: row.run_id })) })
  goto('En vivo')
  expect(get()).toMatchObject({ runId: row.run_id, selectedRunId: row.run_id, runType: 'llm' })
  expect(fetch).toHaveBeenCalledWith(`${LLMS}/${row.run_id}/iterations`)
  expect(fetch).toHaveBeenCalledWith(`${LLMS}/${row.run_id}/top?limit=5`)
  checkLive('LLM', row.run_id)
})

it.each(['llm', 'milestone'])('active %s probe on page load still selects LLM', async run_type => {
  const id = `llm_active_${run_type}`
  api({ [`GET ${LLMS}/active`]: { active: true, run_id: id, run_type, status: 'in_progress' } })
  await mount('live')
  expect(get()).toMatchObject({ runId: id, selectedRunId: id, runType: run_type, status: 'generating' })
  checkLive('LLM', id)
  expect(live().getByRole('button', { name: 'Detener', exact: true })).toBeEnabled()
})

it.each([
  ['llm', 'generating', 'Pausar'], ['llm', 'paused', 'Reanudar'], ['milestone', 'generating', null],
  ['llm', 'completed', null], ['milestone', 'error', null],
] as const)('controls for %s / %s (classic-only pause and active-only stop)', async (runType, status, pause) => {
  api()
  useGeneratorStore.setState({ runId: 'llm_controls', selectedRunId: 'llm_controls', runType, status })
  await act(async () => { render(<LLMResultsPanel section="live" />) })
  const region = live()
  const stop = region.queryByRole('button', { name: 'Detener', exact: true })
  if (status === 'generating' || status === 'paused') expect(stop).toBeEnabled()
  else expect(stop).not.toBeInTheDocument()
  for (const action of ['Pausar', 'Reanudar']) {
    const button = region.queryByRole('button', { name: action, exact: true })
    if (pause === action) expect(button).toBeEnabled()
    else expect(button).not.toBeInTheDocument()
  }
})

it('S5 live in_progress uses Spanish; AUTO has an active stop but no classic pause controls', async () => {
  const progress = { run_id: AUTO, status: 'in_progress', run_type: 'auto', tested: 3, total_strategies: 10 }
  api({ [`GET ${ROOT}/status`]: { status: 'running', progress } })
  await mount('live')
  checkLive('AUTO', AUTO)
  expect(live().getByText('Generando', { exact: true })).toBeVisible()
  expect(live().queryByText(/IN_PROGRESS/i)).not.toBeInTheDocument()
  expect(live().getByRole('button', { name: 'Detener', exact: true })).toBeEnabled()
  expect(live().queryByRole('button', { name: /^(Pausar|Reanudar)$/ })).not.toBeInTheDocument()
})

const persisted = (total?: number) => ({
  run_id: AUTO, launch_mode: 'auto', mode: 'manual', run_type: 'manual', status: 'completed',
  total_tested: 10, total_passed: 3, total_failed: 7, elapsed_seconds: 87.29,
  date_from: '2026-09-01', date_to: '2026-09-30',
  ...(total === undefined ? {} : { total_generated: total }),
})
const loadHistorical = async (row: ReturnType<typeof persisted>, strategies: unknown[] = []) => {
  api({ [`GET ${ROOT}/runs?limit=20`]: [row], [`GET ${ROOT}/runs/${row.run_id}/strategies?passed_only=false`]: strategies })
  await mount('history')
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: row.run_id })) })
  goto('En vivo')
  checkLive('AUTO', row.run_id)
}
const strong = (region: ReturnType<typeof within>, title: string) => region.getByText(title, { exact: true }).parentElement!.querySelector('strong')

it.each([0, undefined, 12])('S4 historical AUTO: 10 tested, generated=%s, own elapsed and filter count', async total => {
  await loadHistorical(persisted(total))
  expect(live().getByText('Completada', { exact: true })).toBeVisible()
  expect(live().getByText('Transcurrido: 1m 27s', { exact: true })).toBeVisible()
  expect(live().queryByRole('button', { name: /^(Detener|Pausar|Reanudar)$/ })).not.toBeInTheDocument()
  expect.soft(screen.getAllByText(total === 12 ? '10 de 12 estrategias · 83%' : '10 testeadas', { exact: true }).find(element => !element.closest('[hidden]'))).toBeVisible()
  expect.soft(screen.queryByText('3 de 10 testeadas pasaron los filtros', { exact: true })).toBeVisible()
  expect.soft(screen.queryByText(/10 de (?:0|—)/)).not.toBeInTheDocument()
  expect(screen.getByText('Pasaron', { exact: true })).toHaveTextContent(/^Pasaron 3$/)
  expect(screen.getByText('Fallaron', { exact: true })).toHaveTextContent(/^Fallaron 7$/)
  goto('Resultados')
  const summary = within(screen.getByRole('region', { name: 'Resumen de la corrida' }))
  expect.soft(strong(summary, 'Estrategias')).toHaveTextContent(total === 12 ? /^10 \/ 12$/ : /^10 testeadas$/)
  expect(strong(summary, 'Estado')).toHaveTextContent(/^Completada$/)
})

it.each([['in_progress', 'Generando'], ['failed', 'Fallida'], ['stopped', 'Detenida'], ['paused', 'Pausada']])(
  'S5 AUTO Resultados localizes %s as %s', async (status, label) => {
    const progress = { run_id: AUTO, status, run_type: 'auto', tested: 2, total_strategies: 8 }
    api()
    // Status comes from the store exactly as after a generator progress event; skip the mount recovery here.
    useGeneratorStore.setState({ runId: AUTO, runType: 'auto', status, progress })
    render(<AutoResults />)
    const summary = within(screen.getByRole('region', { name: 'Resumen de la corrida' }))
    expect(strong(summary, 'Estado')).toHaveTextContent(new RegExp(`^${label}$`))
  },
)

it('S6 AUTO En vivo and Resultados distinguish undefined metrics, unknown count and genuine zeros', async () => {
  const stats = { result_class: 'SCREENING', direction: 'LONG', profit_factor: 0, win_rate: 0, max_drawdown_pct: 0,
    ret_dd_ratio: 0, stagnation_pct: 100, fitness_score: 0, passes_filters: 0 }
  const rows = [0, null, 2].map((total_trades, i) => ({
    ...stats, id: i + 120, strategy_id: i + 120, strategy_name: `Fidelity ${i}`, total_trades,
  }))
  await loadHistorical(persisted(12), rows)
  for (const [i, expectedCount] of ['0', '—', '2'].entries()) {
    const row = within(screen.getByRole('row', { name: new RegExp(`Fidelity ${i}`) }))
    const cells = row.getAllByRole('cell')
    expect(cells[5]).toHaveTextContent(new RegExp(`^${expectedCount}$`))
    expect.soft(cells.slice(2, 5).map(c => c.textContent)).toEqual(i === 2 ? ['0,00', '0,0', '0,0'] : ['—', '—', '—'])
    expect.soft(cells.slice(6, 8).map(c => c.textContent)).toEqual(i === 2 ? ['0,00', '100,0'] : ['—', '—'])
    expect.soft(row.queryAllByTitle('sin trades')).toHaveLength(i === 2 ? 0 : 5)
    expect(cells[8]).toHaveTextContent(/^0,000$/)
  }
  goto('Resultados')
  fireEvent.click(screen.getByRole('checkbox', { name: /Ver todas/ }))
  const table = within(screen.getByRole('table'))
  expect.soft(within(table.getByRole('row', { name: /Fidelity 0/ })).queryAllByTitle('sin trades')).toHaveLength(5)
  expect.soft(within(table.getByRole('row', { name: /Fidelity 1/ })).getAllByRole('cell')[6]).toHaveTextContent(/^—$/)
  expect(within(table.getByRole('row', { name: /Fidelity 2/ })).queryAllByTitle('sin trades')).toHaveLength(0)
})

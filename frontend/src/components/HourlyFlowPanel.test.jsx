import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen, within } from '@testing-library/react'
import { Profiler } from 'react'
import HourlyFlowPanel from './HourlyFlowPanel'

const HOUR = 3_600_000
const T0 = Date.UTC(2026, 11, 24, 10, 0, 0)
const DEFAULT_DEPTH = {
  '1': { bid: 2125.262, ask: 2213.259, imbalance: -0.020283 },
  '2': { bid: 5608.861, ask: 5743.565, imbalance: 0.011866 },
  '3': { bid: 6066.158, ask: 6497.848, imbalance: 0.034359 },
  '5': { bid: 6850.099, ask: 7274.073, imbalance: 0.030018 },
}

function makeRow(ts, overrides = {}) {
  return {
    ts,
    closed: true,
    price_close: 49427.8,
    buy_t0: 114.312,
    sell_t0: 93.796,
    buy_t1: 346.283,
    sell_t1: 249.359,
    buy_t2: 236.205,
    sell_t2: 510.737,
    buy_t3: 50.478,
    sell_t3: 85.09,
    large_net: -309.144,
    small_net: 20.516,
    total_net: -191.704,
    low20_buy: 55.588,
    low20_sell: 75.56,
    high20_buy: 153.685,
    high20_sell: 164.876,
    depth: DEFAULT_DEPTH,
    trades_complete: true,
    depth_status: 'ok',
    depth_as_of: ts + 50 * 60_000,
    source: 'tape',
    ...overrides,
  }
}

function setupFetch(initial = {}) {
  const controls = {
    hours: [],
    health: {
      status: 'ok',
      latest_hour_ts: T0,
      depth_as_of: T0,
      last_refresh_ms: T0,
      positioning: { status: 'ok' },
      error: null,
    },
    hoursError: null,
    healthError: null,
    hoursHttp: null,
    healthHttp: null,
    ...initial,
  }
  const fetchMock = vi.fn(async (url) => {
    const u = String(url)
    if (u.includes('/api/hourly-flow/health')) {
      if (controls.healthError) throw new Error(controls.healthError)
      if (controls.healthHttp) {
        return { ok: false, status: controls.healthHttp.status, json: async () => controls.healthHttp.body }
      }
      return { ok: true, status: 200, json: async () => controls.health }
    }
    if (u.includes('/api/hourly-flow')) {
      if (controls.hoursError) throw new Error(controls.hoursError)
      if (controls.hoursHttp) {
        return { ok: false, status: controls.hoursHttp.status, json: async () => controls.hoursHttp.body }
      }
      return { ok: true, status: 200, json: async () => ({ hours: controls.hours }) }
    }
    throw new Error(`unexpected fetch ${u}`)
  })
  vi.stubGlobal('fetch', fetchMock)
  controls.fetchMock = fetchMock
  return controls
}

async function flushFake(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

function rowByTs(container, ts) {
  return container.querySelector(`[data-testid="hourly-flow-row"][data-ts="${ts}"]`)
}

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
  vi.restoreAllMocks()
})

describe('HourlyFlowPanel', () => {
  it('renders rows newest first with the live hour flagged, readings, and green/red signs', async () => {
    const older = makeRow(T0, {
      large_net: 13,
      depth: { ...DEFAULT_DEPTH, '2': { bid: 100, ask: 90, imbalance: 0.05 } },
    })
    const middle = makeRow(T0 + HOUR, {
      large_net: -25,
      depth: { ...DEFAULT_DEPTH, '2': { bid: 90, ask: 100, imbalance: -0.05 } },
    })
    const live = makeRow(T0 + 2 * HOUR, {
      closed: false,
      large_net: 40,
      depth: { ...DEFAULT_DEPTH, '2': { bid: 100, ask: 90, imbalance: 0.03 } },
    })
    const c = setupFetch({ hours: [older, middle, live] })
    render(<HourlyFlowPanel />)
    await screen.findAllByTestId('hourly-flow-row')

    expect(c.fetchMock).toHaveBeenCalledWith('http://127.0.0.1:8003/api/hourly-flow?hours=72')
    expect(c.fetchMock).toHaveBeenCalledWith('http://127.0.0.1:8003/api/hourly-flow/health')

    const rows = screen.getAllByTestId('hourly-flow-row')
    expect(rows.map((r) => r.getAttribute('data-ts'))).toEqual([
      String(live.ts),
      String(middle.ts),
      String(older.ts),
    ])

    expect(within(rows[0]).getByText('LIVE')).toBeInTheDocument()
    expect(within(rows[1]).queryByText('LIVE')).not.toBeInTheDocument()
    expect(within(rows[0]).getByTestId('cell-reading')).toHaveTextContent('Grandes compran · DOM apoya')
    expect(within(rows[1]).getByTestId('cell-reading')).toHaveTextContent('Grandes venden · DOM apoya')
    expect(within(rows[2]).getByTestId('cell-reading')).toHaveTextContent('Grandes compran · DOM apoya')

    expect(within(rows[0]).getByTestId('cell-large').style.color).toBe('rgb(34, 197, 94)')
    expect(within(rows[1]).getByTestId('cell-large').style.color).toBe('rgb(239, 68, 68)')
    expect(within(rows[0]).getByTestId('cell-large')).toHaveTextContent('+40 BTC')
    expect(within(rows[1]).getByTestId('cell-large')).toHaveTextContent('-25 BTC')

    expect(within(rows[0]).getByTitle(/Bid 100,00 BTC · Ask 90,00 BTC/)).toBeInTheDocument()
  })

  it('shows the opposite reading when large flow and DOM disagree', async () => {
    const row = makeRow(T0, {
      large_net: 25,
      depth: { ...DEFAULT_DEPTH, '2': { bid: 90, ask: 100, imbalance: -0.05 } },
    })
    setupFetch({ hours: [row] })
    render(<HourlyFlowPanel />)
    await screen.findByTestId('hourly-flow-row')
    expect(screen.getByTestId('cell-reading')).toHaveTextContent('Grandes compran · DOM en contra')
  })

  it('marks partial, stale, reseeding and missing depth states without misleading numbers', async () => {
    const ok = makeRow(T0)
    const partial = makeRow(T0 + HOUR, {
      depth_status: 'partial',
      depth: {
        ...DEFAULT_DEPTH,
        '2': null,
        '5': { bid: 7000, ask: 6900, imbalance: 0.014 },
      },
    })
    const stale = makeRow(T0 + 2 * HOUR, { depth_status: 'stale' })
    const reseeding = makeRow(T0 + 3 * HOUR, {
      depth_status: 'reseeding',
      depth: { '1': null, '2': null, '3': null, '5': null },
    })
    const missing = makeRow(T0 + 4 * HOUR, {
      depth_status: 'missing',
      depth: { '1': null, '2': null, '3': null, '5': null },
    })
    setupFetch({ hours: [ok, partial, stale, reseeding, missing] })
    const { container } = render(<HourlyFlowPanel />)
    await screen.findAllByTestId('hourly-flow-row')

    const okDom = within(rowByTs(container, ok.ts)).getByTestId('cell-dom')
    expect(okDom.style.color).toBe('var(--color-text-secondary)')
    expect(okDom).toHaveTextContent('2%')
    expect(okDom).toHaveTextContent('+1,19%')

    const partialDom = within(rowByTs(container, partial.ts)).getByTestId('cell-dom')
    expect(partialDom.style.color).toBe('var(--color-text-muted)')
    expect(partialDom).toHaveTextContent('parcial')
    expect(partialDom).toHaveTextContent('—')
    expect(partialDom).toHaveTextContent('+1,40%')
    expect(partialDom.getAttribute('title')).toMatch(/partial|parcial/i)

    const staleDom = within(rowByTs(container, stale.ts)).getByTestId('cell-dom')
    expect(staleDom.style.color).toBe('var(--color-text-muted)')
    expect(staleDom).toHaveTextContent(/desactualizado/i)
    expect(staleDom).not.toHaveTextContent('%')
    expect(staleDom.getAttribute('title')).toMatch(/stale/i)

    for (const [row, label] of [[reseeding, /re-siembra/i], [missing, /sin datos/i]]) {
      const dom = within(rowByTs(container, row.ts)).getByTestId('cell-dom')
      expect(dom.style.color).toBe('var(--color-text-muted)')
      expect(dom).toHaveTextContent(label)
      expect(dom).not.toHaveTextContent('%')
    }
  })

  it('marks rows with incomplete trades', async () => {
    const complete = makeRow(T0)
    const incomplete = makeRow(T0 + HOUR, { trades_complete: false })
    setupFetch({ hours: [complete, incomplete] })
    const { container } = render(<HourlyFlowPanel />)
    await screen.findAllByTestId('hourly-flow-row')

    const inc = within(rowByTs(container, incomplete.ts)).getByText(/incompleto/i)
    expect(inc).toHaveAttribute('title', expect.stringMatching(/agg_trade_id/))
    expect(within(rowByTs(container, complete.ts)).queryByText(/incompleto/i)).not.toBeInTheDocument()
  })

  it('keeps last data dimmed and shows a disconnected badge when health fails on a later poll', async () => {
    vi.useFakeTimers()
    const c = setupFetch({ hours: [makeRow(T0)] })
    render(<HourlyFlowPanel />)
    await flushFake(0)
    expect(screen.getByTestId('hourly-flow-row')).toBeInTheDocument()
    expect(screen.queryByTestId('hourly-flow-disconnected')).toBeNull()
    expect(screen.getByTestId('hourly-flow-data').style.opacity).toBe('1')

    c.healthError = 'sin respuesta'
    await flushFake(10_000)
    const badge = screen.getByTestId('hourly-flow-disconnected')
    expect(badge).toHaveTextContent('Desconectado')
    expect(badge).toHaveAttribute('title', expect.stringContaining('sin respuesta'))
    expect(screen.getByTestId('hourly-flow-row')).toBeInTheDocument()
    expect(screen.getByTestId('hourly-flow-data').style.opacity).toBe('0.55')

    c.healthError = null
    await flushFake(10_000)
    expect(screen.queryByTestId('hourly-flow-disconnected')).toBeNull()
    expect(screen.getByTestId('hourly-flow-data').style.opacity).toBe('1')
  })

  it('keeps last rows and surfaces API error JSON on a failed refresh', async () => {
    vi.useFakeTimers()
    const c = setupFetch({ hours: [makeRow(T0)] })
    render(<HourlyFlowPanel />)
    await flushFake(0)
    const firstRow = screen.getByTestId('hourly-flow-row')

    c.hoursHttp = { status: 503, body: { detail: 'servicio en reconstrucción' } }
    await flushFake(10_000)
    const badge = screen.getByTestId('hourly-flow-disconnected')
    expect(badge).toHaveAttribute('title', expect.stringContaining('servicio en reconstrucción'))
    expect(screen.getByTestId('hourly-flow-row')).toBe(firstRow)
    expect(screen.getByTestId('hourly-flow-data').style.opacity).toBe('0.55')
  })

  it('reports API error JSON without crashing when no data was loaded', async () => {
    setupFetch({
      hoursHttp: { status: 503, body: { detail: 'servidor reiniciando' } },
      healthHttp: { status: 503, body: { detail: 'servidor reiniciando' } },
    })
    render(<HourlyFlowPanel />)
    const badge = await screen.findByTestId('hourly-flow-disconnected')
    expect(badge).toHaveAttribute('title', expect.stringContaining('servidor reiniciando'))
    expect(screen.getByText(/Sin datos del indicador/i)).toBeInTheDocument()
  })

  it('renders once per poll when data is unchanged', async () => {
    vi.useFakeTimers()
    setupFetch({ hours: [makeRow(T0)] })
    const onRender = vi.fn()
    render(
      <Profiler id="hourly-flow" onRender={onRender}>
        <HourlyFlowPanel />
      </Profiler>,
    )
    await flushFake(0)
    expect(screen.getByTestId('hourly-flow-row')).toBeInTheDocument()
    const before = onRender.mock.calls.length
    await flushFake(10_000)
    expect(onRender.mock.calls.length - before).toBe(1)
  })

  it('clears its polling timer on unmount', async () => {
    vi.useFakeTimers()
    const c = setupFetch({ hours: [makeRow(T0)] })
    const view = render(<HourlyFlowPanel />)
    await flushFake(0)
    expect(vi.getTimerCount()).toBe(1)
    const callsBefore = c.fetchMock.mock.calls.length
    view.unmount()
    expect(vi.getTimerCount()).toBe(0)
    await flushFake(20_000)
    expect(c.fetchMock.mock.calls.length).toBe(callsBefore)
  })

  it('uses VITE_HOURLY_FLOW_URL when set', async () => {
    vi.resetModules()
    vi.stubEnv('VITE_HOURLY_FLOW_URL', 'http://127.0.0.1:9103/')
    const { default: EnvPanel } = await import('./HourlyFlowPanel')
    const c = setupFetch({ hours: [makeRow(T0)] })
    render(<EnvPanel />)
    await screen.findByTestId('hourly-flow-row')
    expect(c.fetchMock).toHaveBeenCalledWith('http://127.0.0.1:9103/api/hourly-flow?hours=72')
    expect(c.fetchMock).toHaveBeenCalledWith('http://127.0.0.1:9103/api/hourly-flow/health')
  })
})

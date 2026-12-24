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

function makeModelScore(overrides = {}) {
  return {
    status: 'ok',
    generated_at: '2026-12-24T19:15:44Z',
    hour_ts: '2026-12-24T19:00:00Z',
    score_percentile: 74.0741,
    label: 'neutral',
    decision_ts: '2026-12-24T16:00:00Z',
    decision_score_percentile: 80.0926,
    target_exposure: 0.063285,
    previous_exposure: 0.020792,
    rules: { long: 3, short: 0, flat: 9 },
    next_decision_ts: '2026-12-24T20:00:00Z',
    contributions_ridge: {
      order_flow: -0.0032,
      order_book: -0.3403,
      positioning: 0.4651,
      price_volatility: -0.0712,
      levels: 0.0908,
    },
    data_quality: { not_available_reasons: [] },
    approved_for_trading: false,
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
    modelScore: null,
    hoursError: null,
    healthError: null,
    modelScoreError: null,
    hoursHttp: null,
    healthHttp: null,
    modelScoreHttp: null,
    ...initial,
  }
  const fetchMock = vi.fn(async (url) => {
    const u = String(url)
    if (u.includes('/api/hourly-flow/model-score')) {
      if (controls.modelScoreError) throw new Error(controls.modelScoreError)
      if (controls.modelScoreHttp) {
        return {
          ok: false,
          status: controls.modelScoreHttp.status,
          json: async () => controls.modelScoreHttp.body,
        }
      }
      if (controls.modelScore === null) {
        // Older service without the endpoint hides the strip.
        return { ok: false, status: 404, json: async () => ({ detail: 'Not Found' }) }
      }
      return { ok: true, status: 200, json: async () => controls.modelScore }
    }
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
    expect(c.fetchMock).toHaveBeenCalledWith('http://127.0.0.1:9103/api/hourly-flow/model-score')
  })

  it('shows the live model score strip above the table with gauge, posture, pushes and notice', async () => {
    const c = setupFetch({ hours: [makeRow(T0)], modelScore: makeModelScore() })
    const { container } = render(<HourlyFlowPanel />)
    await screen.findByTestId('hourly-flow-row')

    expect(c.fetchMock).toHaveBeenCalledWith('http://127.0.0.1:8003/api/hourly-flow/model-score')
    const strip = screen.getByTestId('model-score-strip')
    const data = screen.getByTestId('hourly-flow-data')
    expect(strip.compareDocumentPosition(data) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()

    expect(within(strip).getByText('Modelo')).toBeInTheDocument()
    expect(screen.getByTestId('model-score-value')).toHaveTextContent('74,1')
    expect(screen.getByTestId('model-score-label')).toHaveTextContent('neutral')
    expect(screen.getByTestId('model-score-gauge')).toBeInTheDocument()
    expect(screen.getByTestId('model-score-mark-10').style.left).toBe('10%')
    expect(screen.getByTestId('model-score-mark-50').style.left).toBe('50%')
    expect(screen.getByTestId('model-score-mark-90').style.left).toBe('90%')
    expect(screen.getByTestId('model-score-fill').style.width).toBe('74.0741%')
    expect(screen.getByTestId('model-score-fill').style.backgroundColor).toBe('rgb(148, 163, 184)')

    expect(screen.getByTestId('model-score-position')).toHaveTextContent('Largo 6 %')
    expect(screen.getByTestId('model-score-next-decision')).toHaveTextContent('próxima decisión 20:00 UTC')
    expect(screen.getByTestId('model-score-pushes')).toHaveTextContent('▲ posicionamiento · ▼ DOM')

    const info = screen.getByTestId('model-score-info')
    expect(info).toHaveTextContent('Informativo · no opera')
    expect(info.tagName).toBe('SPAN')
    expect(info.closest('button')).toBeNull()
    expect(within(strip).queryByRole('button')).toBeNull()
    // compact strip wraps instead of overflowing narrow columns
    expect(strip.style.flexWrap).toBe('wrap')
    expect(strip.style.maxWidth).toBe('100%')
    expect(strip.style.minWidth).toBe('0px')
    expect(strip.style.boxSizing).toBe('border-box')
    // table still renders below
    expect(container.querySelectorAll('[data-testid="hourly-flow-row"]')).toHaveLength(1)
  })

  it('colours the gauge and words by label', async () => {
    const expected = [
      ['compra fuerte', 'rgb(34, 197, 94)'],
      ['venta fuerte', 'rgb(239, 68, 68)'],
      ['neutral', 'rgb(148, 163, 184)'],
    ]
    for (const [label, color] of expected) {
      cleanup()
      setupFetch({ hours: [makeRow(T0)], modelScore: makeModelScore({ label }) })
      render(<HourlyFlowPanel />)
      await screen.findByTestId('model-score-strip')
      expect(screen.getByTestId('model-score-fill').style.backgroundColor).toBe(color)
      expect(screen.getByTestId('model-score-label')).toHaveTextContent(label)
    }
  })

  it('formats posture from target_exposure in European format and handles no position', async () => {
    const cases = [
      [-0.1234, 'Corto 12 %'],
      [0.0049, 'Sin posición'],
      [-0.0049, 'Sin posición'],
      [0, 'Sin posición'],
      [0.005, 'Largo 1 %'],
    ]
    for (const [target_exposure, text] of cases) {
      cleanup()
      setupFetch({
        hours: [makeRow(T0)],
        modelScore: makeModelScore({ target_exposure, next_decision_ts: '2026-12-25T04:05:00Z' }),
      })
      render(<HourlyFlowPanel />)
      await screen.findByTestId('model-score-strip')
      expect(screen.getByTestId('model-score-position')).toHaveTextContent(text)
      expect(screen.getByTestId('model-score-next-decision')).toHaveTextContent('próxima decisión 04:05 UTC')
    }
  })

  it('maps the two strongest ridge contributions to plain Spanish with signs', async () => {
    setupFetch({
      hours: [makeRow(T0)],
      modelScore: makeModelScore({
        contributions_ridge: {
          order_flow: 0.2,
          order_book: -0.9,
          positioning: 0.1,
          price_volatility: 0.5,
          levels: -0.05,
        },
      }),
    })
    render(<HourlyFlowPanel />)
    await screen.findByTestId('model-score-strip')
    expect(screen.getByTestId('model-score-pushes')).toHaveTextContent('▼ DOM · ▲ precio')
  })

  it('shows greyed Sin puntaje with plain Spanish reasons and keeps the table working', async () => {
    const cases = [
      [
        makeModelScore({
          status: 'not_available',
          score_percentile: null,
          label: null,
          contributions_ridge: null,
          data_quality: {
            not_available_reasons: [
              'last_hour_lacks_trades',
              'more_than_10pct_of_168h_lack_trades_or_depth',
            ],
          },
        }),
        /la última hora no tiene trades/i,
      ],
      [makeModelScore({ status: 'stale', score_percentile: null, label: null }), /desactualizada/i],
      [makeModelScore({ status: 'missing' }), /sin archivo/i],
      [makeModelScore({ status: 'error' }), /no se pudo leer/i],
    ]
    for (const [modelScore, reasonRe] of cases) {
      cleanup()
      setupFetch({ hours: [makeRow(T0)], modelScore })
      render(<HourlyFlowPanel />)
      await screen.findByTestId('hourly-flow-row')
      const strip = screen.getByTestId('model-score-strip')
      expect(strip.style.color).toBe('var(--color-text-muted)')
      expect(strip).toHaveTextContent('Sin puntaje')
      expect(screen.getByTestId('model-score-reason')).toHaveTextContent(reasonRe)
      expect(screen.queryByTestId('model-score-gauge')).toBeNull()
      expect(screen.queryByTestId('model-score-position')).toBeNull()
      expect(screen.getByTestId('model-score-info')).toHaveTextContent('Informativo · no opera')
      expect(screen.getByTestId('hourly-flow-row')).toBeInTheDocument()
    }
  })

  it('hides the strip when an older service responds 404', async () => {
    setupFetch({
      hours: [makeRow(T0)],
      modelScoreHttp: { status: 404, body: { detail: 'Not Found' } },
    })
    render(<HourlyFlowPanel />)
    await screen.findByTestId('hourly-flow-row')
    expect(screen.queryByTestId('model-score-strip')).toBeNull()
    expect(screen.getByTestId('hourly-flow-row')).toBeInTheDocument()
  })

  it('fetches model score in the same 10 s poll with one render and updates in place', async () => {
    vi.useFakeTimers()
    const c = setupFetch({ hours: [makeRow(T0)], modelScore: makeModelScore() })
    const onRender = vi.fn()
    render(
      <Profiler id="hourly-flow" onRender={onRender}>
        <HourlyFlowPanel />
      </Profiler>,
    )
    await flushFake(0)
    expect(screen.getByTestId('model-score-value')).toHaveTextContent('74,1')
    const scoreCalls = () => c.fetchMock.mock.calls.filter(([u]) => String(u).includes('/model-score')).length
    expect(scoreCalls()).toBe(1)
    const before = onRender.mock.calls.length
    await flushFake(10_000)
    expect(scoreCalls()).toBe(2)
    expect(onRender.mock.calls.length - before).toBe(1)

    c.modelScore = makeModelScore({
      score_percentile: 95.2,
      label: 'compra fuerte',
      target_exposure: -0.12,
    })
    await flushFake(10_000)
    expect(onRender.mock.calls.length - before).toBe(2)
    expect(screen.getByTestId('model-score-value')).toHaveTextContent('95,2')
    expect(screen.getByTestId('model-score-label')).toHaveTextContent('compra fuerte')
    expect(screen.getByTestId('model-score-position')).toHaveTextContent('Corto 12 %')
  })
})

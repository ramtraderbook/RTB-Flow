import { Profiler } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router-dom'
import ModelPage from './ModelPage'
import paperRunning from '../components/model/__fixtures__/paper-running.json'
import paperNever from '../components/model/__fixtures__/paper-never-started.json'

const HOUR = 3_600_000
const T0 = Date.UTC(2026, 11, 24, 0, 0, 0)

function iso(ms: number) {
  return new Date(ms).toISOString().replace('.000Z', 'Z')
}

function makeScore(overrides: Record<string, unknown> = {}) {
  return {
    status: 'ok',
    generated_at: '2026-12-25T16:12:09Z',
    hour_ts: '2026-12-25T05:00:00Z',
    score_percentile: 62.4074,
    label: 'neutral',
    decision_ts: '2026-12-25T04:00:00Z',
    decision_score_percentile: 62.4074,
    target_exposure: 0.020792,
    previous_exposure: 0.020792,
    rules: { long: 1, short: 0, flat: 11 },
    next_decision_ts: '2026-12-25T08:00:00Z',
    contributions_ridge: {
      order_flow: 0.2184, order_book: -0.3592, positioning: 0.5446,
      price_volatility: 0.0537, levels: 0.0756,
    },
    data_quality: { not_available_reasons: [] },
    approved_for_trading: false,
    ...overrides,
  }
}

function makeHistoryRecord(index: number, overrides: Record<string, unknown> = {}) {
  const ts = T0 + index * HOUR
  const hourTs = iso(ts)
  const decisionMs = Math.floor(ts / (4 * HOUR)) * (4 * HOUR)
  const cp = 48000 + index * 10
  return {
    approved_for_trading: false,
    hour_ts: hourTs,
    source: index >= 29 ? 'recalculated' : 'live',
    generated_at: '2026-12-25T15:12:00Z',
    score_status: 'ok',
    reason: [],
    score_percentile: index === 29 ? 62.4074 : 75.7407,
    label: 'neutral',
    price_close: index === 29 ? 49435.3 : cp,
    price_high: index === 29 ? 49509.7 : cp + 200,
    price_low: index === 29 ? 49072.8 : cp - 200,
    forecasts: index === 29
      ? { '8h': 0.1856, '24h': 0.2266, '72h': 0.3186 }
      : { '8h': -0.5, '24h': -0.4, '72h': -0.3 },
    contributions_ridge: index === 29
      ? { order_flow: 0.2184, order_book: -0.3592, positioning: 0.5446, price_volatility: 0.0537, levels: 0.0756 }
      : { order_flow: 0.9, order_book: 0.1, positioning: -0.2, price_volatility: 0.0, levels: 0.1 },
    decision_ts: iso(decisionMs),
    execution_ts: iso(decisionMs + 5 * 60_000),
    execution_price: null,
    decision_score_percentile: 78.6111,
    decision_status: 'applied',
    target_exposure: 0.020792,
    previous_exposure: 0.020792,
    rules: { long: 1, short: 0, flat: 11 },
    decision_model_month: '2026-12',
    model_month: '2026-12',
    inputs: {
      large_trade_delta_btc: index === 29 ? 999 : index,
      small_trade_delta_btc: index,
      delta_ratio_24h: -0.003,
      dom_imbalance_1pct: 0.048,
      dom_imbalance_2pct: 0.0405,
      open_interest: 116639.32,
      funding_bps: 0,
      top_trader_ratio: 1.9287,
      global_ratio: 1.3337,
      prior_day_vpoc: 48605,
      prior_day_vpoc_distance_pct: 1.7591,
    },
    ...overrides,
  }
}

function makeHistory(overrides: Record<string, unknown> = {}) {
  const hours = Array.from({ length: 30 }, (_, i) => makeHistoryRecord(i))
  return {
    status: 'ok',
    approved_for_trading: false,
    warning: 'display only',
    hours_requested: 168,
    latest_hour_ts: hours[hours.length - 1].hour_ts,
    hours,
    skipped_lines: 0,
    truncated: false,
    reason: null,
    ...overrides,
  }
}

function makeOpenTrade(overrides: Record<string, unknown> = {}) {
  return {
    virtual: true,
    side: 'long',
    status: 'open',
    entry_ts: '2026-12-23T00:05:00Z',
    entry_price: 48007.9,
    average_entry: 48956.665252,
    additions: [{
      ts: '2026-12-24T16:05:00Z', price: 49420.9, exposure_before: 0.020792,
      exposure_after: 0.063285, added: 0.042493, provisional: false,
    }],
    exposure: 0.020792,
    close_ts: null,
    close_price: null,
    gross_percent: 0.045083,
    costs_percent: 0.012281,
    funding_percent: 0.002657,
    unrealized_percent_of_capital: 0.030145,
    result_percent_of_capital: null,
    entry_pre_window: false,
    pending_execution_price: false,
    entry_provisional: false,
    average_entry_provisional: false,
    funding_complete: true,
    reason: null,
    ...overrides,
  }
}

function makeClosedTrade(index: number, result: number, overrides: Record<string, unknown> = {}) {
  const day = String(10 + index).padStart(2, '0')
  return {
    virtual: true,
    side: index % 2 === 0 ? 'long' : 'short',
    status: 'closed',
    entry_ts: `2026-12-${day}T00:05:00Z`,
    entry_price: 49000 + index * 10,
    average_entry: 49000 + index * 10,
    additions: [],
    exposure: 0.2,
    close_ts: `2026-12-${day}T12:00:00Z`,
    close_price: 49000 + index * 10 + result,
    gross_percent: result + 0.03,
    costs_percent: 0.03,
    funding_percent: 0,
    unrealized_percent_of_capital: null,
    result_percent_of_capital: result,
    entry_pre_window: false,
    pending_execution_price: false,
    entry_provisional: false,
    average_entry_provisional: false,
    funding_complete: true,
    reason: null,
    ...overrides,
  }
}

function makeTrades(overrides: Record<string, unknown> = {}) {
  return {
    status: 'ok',
    approved_for_trading: false,
    warning: 'virtual simulated',
    virtual: true,
    current_price: 49435.3,
    current_price_hour_ts: '2026-12-25T05:00:00Z',
    latest_decision_ts: '2026-12-25T04:00:00Z',
    open: [makeOpenTrade()],
    closed: [],
    decisions: 43,
    skipped_lines: 0,
    truncated: false,
    reason: null,
    ...overrides,
  }
}

function makeResults(overrides: Record<string, unknown> = {}) {
  return {
    schema_version: 1,
    status: 'ok',
    approved_for_trading: false,
    warning: 'research only',
    generated_at: '2026-12-25T16:00:00Z',
    source: 'results/multi_signal/report/{metrics.json,ui_data.json}',
    backtesting: {
      source: 'results/multi_signal/report/{metrics.json,ui_data.json}',
      generated_at: '2026-12-25T14:00:00Z',
      periods: {
        source: 'results/multi_signal/report/metrics.json',
        generated_at: '2026-12-25T14:00:00Z',
        items: [
          {
            id: 'spot_2018_2019', label: '2018–19 spot · sin DOM', has_dom: false, market: 'spot',
            source: 'metrics.json#S', generated_at: '2026-12-25T14:00:00Z',
            metrics: { trades: 192, pf: 1.62, wr: 55.73, dd: 11.32, anual: 20.71, estanc_dias: 120, estanc_fin: '2019-10-02' },
          },
          {
            id: 'nodom_2021_2023', label: '2021–23 sin DOM', has_dom: false, market: 'perp',
            source: 'metrics.json#A', generated_at: '2026-12-25T14:00:00Z',
            metrics: { trades: 171, pf: 2.0, wr: 48.54, dd: 15.28, anual: 21.84, estanc_dias: 216, estanc_fin: '2023-01-20' },
          },
          {
            id: 'dom_2024_2026', label: '2024–26 con DOM', has_dom: true, market: 'perp',
            source: 'metrics.json#B', generated_at: '2026-12-25T14:00:00Z',
            metrics: { trades: 221, pf: 1.65, wr: 47.06, dd: 26.29, anual: 19.32, estanc_dias: 564, estanc_fin: '2026-11-17', gan_media: 1.4, perd_media: -0.75, sharpe: 1.32, racha_perd: 9 },
          },
        ],
      },
      metrics: {
        source: 'results/multi_signal/report/metrics.json',
        generated_at: '2026-12-25T14:00:00Z',
        data: { 'B 2024-26 con DOM TOTAL': { trades: 221, pf: 1.65 } },
      },
      equity: {
        source: 'ui_data.json#equity_weekly',
        generated_at: '2026-12-25T14:00:00Z',
        series: [['2024-01-01', 0.15, 0.0], ['2024-01-08', 2.5, 0.0], ['2024-01-15', 0.5, 2.0]],
      },
      drawdown: {
        source: 'ui_data.json#equity_weekly',
        generated_at: '2026-12-25T14:00:00Z',
        series: [['2024-01-01', 0.0], ['2024-01-15', 2.0]],
      },
      monthly: {
        source: 'ui_data.json#monthly',
        generated_at: '2026-12-25T14:00:00Z',
        series: [['2024-01', -0.21], ['2024-02', 2.72]],
      },
      trades: {
        source: 'ui_data.json#trades_last',
        generated_at: '2026-12-25T14:00:00Z',
        total: 221,
        items: [
          { open: '2026-06-24 20:00:00', close: '2026-06-26 00:00:00', side: 'Corto', hours: 28, entry: 60211.9, exit: 59794.2, max_exposure: 20.9, pnl_pct: 0.12 },
          { open: '2026-12-10 16:00:00', close: '2026-12-15 00:00:00', side: 'Largo', hours: 104, entry: 47274.8, exit: 45767.4, max_exposure: 6.2, pnl_pct: -0.01 },
        ],
      },
      note: 'Datos reales del backtest de investigacion.',
    },
    full_replay: null,
    ...overrides,
  }
}

function makeNautilusTrade(index: number, pnl: number, side: string, year: number) {
  const day = String(1 + (index % 28)).padStart(2, '0')
  const month = String(1 + (index % 12)).padStart(2, '0')
  return {
    id: index + 1,
    open: `${year}-${month}-${day} 00:00:00`,
    close: `${year}-${month}-${day} 04:00:00`,
    side,
    hours: 4,
    entry: 50000 + index,
    exit: 50100 + index,
    max_exposure: 25,
    pnl_pct: pnl,
  }
}

function makeNautilusResults() {
  const topSum = 71.77248324719336
  const total = 57.508358581311775
  const rest = total - topSum
  const p2Items = Array.from({ length: 221 }, (_, i) =>
    makeNautilusTrade(i, i < 10 ? 7.177248324719336 : rest / 211, i % 2 ? 'short' : 'long', 2024))
  const p1Items = [
    makeNautilusTrade(0, 10, 'long', 2021),
    makeNautilusTrade(1, -4, 'short', 2021),
  ]
  const equityRows = Array.from({ length: 10 }, (_, i) => {
    const eq = i * 4
    const dd = i >= 2 && i <= 7 ? 5 : 0
    return [`2024-01-${String(i + 1).padStart(2, '0')}`, eq, dd]
  })
  return makeResults({
    backtesting: {
      ...makeResults().backtesting,
      source: 'results/multi_signal/full_replay/stats.json',
      main_source: 'Nautilus',
      generated_at: '2026-12-25T16:58:35+00:00',
      periods: {
        source: 'results/multi_signal/full_replay/stats.json',
        generated_at: '2026-12-25T16:58:35+00:00',
        items: [
          {
            id: 'spot_2018_2019', label: '2018–19 spot · sin DOM', short_label: '2018–19', has_dom: false, market: 'spot',
            methodology: 'cálculo de investigación', source: 'metrics.json#S', generated_at: '2026-12-25T14:00:00Z',
            costs: { fee_pct_per_side: 0.065, funding_included: true, source: 'ui_data.json#note' },
            metrics: {
              trades: 192, pf: 1.62, wr: 55.73, dd: 11.32, anual: 20.71, total: 39.44, compuesto_total: 44.52,
              sharpe: 1.27, sortino: 2.13, mejor: 16.98, peor: -5.13, dur_media_h: 60.44, dur_med_h: 36,
              largos: 82, cortos: 110, pf_largos: 2.42, pf_cortos: 1.26, meses_pos: 17, meses: 23, racha_perd: 5,
              estanc_dias: 120, estanc_fin: '2019-10-02', ret_dd_anual: 1.83,
            },
          },
          {
            id: 'nodom_2021_2023', label: '2021–23 sin DOM', short_label: '2021–23', has_dom: false, market: 'perp',
            methodology: 'Nautilus', source: 'results/multi_signal/full_replay/stats.json#versions.P1', generated_at: '2026-12-25T16:58:35+00:00',
            costs: { fee_pct_per_side: 0.055, funding_included: true, source: 'full_replay/P1/fills.csv' },
            metrics: {
              trades: 171, pf: 2.04, wr: 47.95, dd: 14.8, anual: 22.49, total: 67.46, compuesto_total: 90.5,
              sharpe: 1.5, sortino: 2.45, mejor: 13.38, peor: -4.13, dur_media_h: 115.6, dur_med_h: 68,
              largos: 86, cortos: 85, pf_largos: 2.14, pf_cortos: 1.93, comisiones: 5.5, funding_pagado: 0.4,
              meses_pos: 21, meses: 36, racha_perd: 6, estanc_inicio: '2022-06-19', estanc_fin: '2023-01-19',
              estanc_dias: 215, ret_dd_anual: 1.52,
            },
          },
          {
            id: 'dom_2024_2026', label: '2024–26 con DOM', short_label: '2024–26', has_dom: true, market: 'perp',
            methodology: 'Nautilus', source: 'results/multi_signal/full_replay/stats.json#versions.P2', generated_at: '2026-12-25T16:58:35+00:00',
            costs: { fee_pct_per_side: 0.055, funding_included: true, source: 'full_replay/P2/fills.csv' },
            metrics: {
              trades: 221, pf: 1.66, wr: 47.06, dd: 25.18, anual: 19.45, total: 57.51, compuesto_total: 71.18,
              sharpe: 1.326, sortino: 1.94, mejor: 10.79, peor: -7.37, dur_media_h: 87.76, dur_med_h: 60,
              largos: 101, cortos: 120, pf_largos: 1.68, pf_cortos: 1.64, comisiones: 9.07, funding_pagado: -1.32,
              meses_pos: 20, meses: 36, racha_perd: 9, gan_media: 1.39, perd_media: -0.75,
              estanc_inicio: '2024-01-03', estanc_fin: '2024-01-08', estanc_dias: 559, ret_dd_anual: 0.77,
            },
          },
        ],
      },
      equity: { source: 'results/multi_signal/full_replay/P2/daily.csv', series: equityRows },
      drawdown: { source: 'results/multi_signal/full_replay/P2/daily.csv', series: equityRows.map((r) => [r[0], r[2]]) },
      monthly: { source: 'results/multi_signal/full_replay/stats.json#versions.P2.total.monthly', series: [['2024-01', -0.3], ['2024-02', 3.0]] },
      trades: { source: 'results/multi_signal/full_replay/P2/fills.csv', total: 221, items: p2Items, methodology: 'Nautilus' },
      series_by_period: {
        nodom_2021_2023: {
          equity: { source: 'results/multi_signal/full_replay/P1/daily.csv', series: [['2021-01-01', 10, 0], ['2021-01-02', 20, 0]] },
          drawdown: { source: 'results/multi_signal/full_replay/P1/daily.csv', series: [['2021-01-01', 0], ['2021-01-02', 0]] },
          monthly: { source: 'results/multi_signal/full_replay/stats.json#versions.P1.total.monthly', series: [['2021-01', 10.5]] },
          trades: { source: 'results/multi_signal/full_replay/P1/fills.csv', total: 2, items: p1Items, methodology: 'Nautilus' },
        },
        dom_2024_2026: {
          equity: { source: 'results/multi_signal/full_replay/P2/daily.csv', series: equityRows },
          drawdown: { source: 'results/multi_signal/full_replay/P2/daily.csv', series: equityRows.map((r) => [r[0], r[2]]) },
          monthly: { source: 'results/multi_signal/full_replay/stats.json#versions.P2.total.monthly', series: [['2024-01', -0.3], ['2024-02', 3.0]] },
          trades: { source: 'results/multi_signal/full_replay/P2/fills.csv', total: 221, items: p2Items, methodology: 'Nautilus' },
        },
      },
    },
    full_replay: {
      source: 'results/multi_signal/full_replay/stats.json',
      generated_at: '2026-12-25T16:58:35+00:00',
      data: {
        schema: 'btc_multi_signal_full_replay_stats_v1',
        research_only: true,
        promotion_warning: 'Research only. Not approved for paper or real money.',
        versions: {
          P1: { model: 'P1_no_DOM', window: { start: '2021-01-01', end_exclusive: '2024-01-01' }, total: { trades: { trades: 171 }, total_return_simple_pct: 67.46, annual_return_simple_pct: 22.49, sharpe: 1.5, max_drawdown_pct: 14.8, stagnation_days: 215, stagnation_end: '2023-01-19' } },
          P2: { model: 'P2_v1_DOM', window: { start: '2024-01-01', end_exclusive: '2026-12-15' }, total: { trades: { trades: 221 }, total_return_simple_pct: 57.51, annual_return_simple_pct: 19.45, sharpe: 1.326, max_drawdown_pct: 25.18, stagnation_days: 559, stagnation_end: '2026-11-12' } },
        },
      },
    },
  })
}

function setupFetch(initial: Record<string, unknown> = {}) {
  const controls: any = {
    score: makeScore(),
    history: makeHistory(),
    trades: makeTrades(),
    results: makeResults(),
    scoreError: null,
    historyError: null,
    tradesError: null,
    resultsError: null,
    scoreHttp: null,
    historyHttp: null,
    tradesHttp: null,
    resultsHttp: null,
    ...initial,
  }
  const fetchMock = vi.fn(async (url: string) => {
    const u = String(url)
    const route =
      u.includes('/model-score') ? 'score' :
      u.includes('/model-history') ? 'history' :
      u.includes('/model-trades') ? 'trades' :
      u.includes('/model-results') ? 'results' : null
    if (!route) throw new Error(`unexpected fetch ${u}`)
    if (controls[`${route}Error`]) throw new Error(controls[`${route}Error`])
    if (controls[`${route}Http`]) {
      return { ok: false, status: controls[`${route}Http`].status, json: async () => controls[`${route}Http`].body }
    }
    const body = controls[route]
    if (body === null) return { ok: false, status: 404, json: async () => ({ detail: 'Not Found' }) }
    return { ok: true, status: 200, json: async () => body }
  })
  vi.stubGlobal('fetch', fetchMock)
  controls.fetchMock = fetchMock
  return controls
}

function LocationProbe() {
  const loc = useLocation()
  return <div data-testid="location">{`${loc.pathname}${loc.search}`}</div>
}

function renderPage(path = '/modelo') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <ModelPage />
      <LocationProbe />
    </MemoryRouter>,
  )
}

async function flush(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

beforeEach(() => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('ModelPage', () => {
  it('fetches the four loopback endpoints and renders the four tabs from the URL', async () => {
    const c = setupFetch()
    renderPage('/modelo')
    await screen.findByTestId('model-page')

    expect(c.fetchMock).toHaveBeenCalledWith('http://127.0.0.1:8003/api/hourly-flow/model-score')
    expect(c.fetchMock).toHaveBeenCalledWith('http://127.0.0.1:8003/api/hourly-flow/model-history?hours=168')
    expect(c.fetchMock).toHaveBeenCalledWith('http://127.0.0.1:8003/api/hourly-flow/model-trades')
    expect(c.fetchMock).toHaveBeenCalledWith('http://127.0.0.1:8003/api/hourly-flow/model-results')

    expect(screen.getByRole('link', { name: 'En vivo' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Decisiones' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Operación' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Resultados' })).toBeInTheDocument()
    expect(screen.getAllByText(/Informativo · no opera/).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: /Paper/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /Real/ })).toBeDisabled()

    await userEvent.click(screen.getByRole('link', { name: 'Decisiones' }))
    expect(screen.getByTestId('location')).toHaveTextContent('/modelo?tab=decisiones')
    await screen.findByText('El recorrido del modelo')

    await userEvent.click(screen.getByRole('link', { name: 'Operación' }))
    expect(screen.getByTestId('location')).toHaveTextContent('/modelo?tab=operacion')
    await screen.findByText('La operación, paso a paso')

    await userEvent.click(screen.getByRole('link', { name: 'Resultados' }))
    expect(screen.getByTestId('location')).toHaveTextContent('/modelo?tab=resultados')
    await screen.findByTestId('backtesting-block')

    cleanup()
    renderPage('/modelo?tab=resultados')
    await screen.findByTestId('backtesting-block')
  })

  it('uses the selected hour contributions, forecasts and marks recalculated hours', async () => {
    setupFetch()
    renderPage('/modelo')
    const chart = await screen.findByTestId('history-chart')
    const contributions = screen.getByTestId('contributions-card')
    expect(contributions).toHaveTextContent(/posicionamiento/)
    expect(contributions).toHaveTextContent(/DOM/)
    expect(screen.getAllByText(/estimación, no promesa/).length).toBeGreaterThan(0)
    expect(screen.getByTestId('selected-hour-readout')).toHaveTextContent(/recalculada/i)
    expect(screen.getByTestId('estimate-card')).toHaveTextContent('+0,19 %')

    fireEvent.keyDown(chart, { key: 'ArrowLeft' })
    await waitFor(() => {
      expect(contributions).toHaveTextContent(/flujo/)
    })
    expect(contributions).toHaveTextContent(/niveles/)
    expect(screen.getByTestId('estimate-card')).toHaveTextContent('-0,50 %')
    expect(screen.getByTestId('selected-hour-readout')).not.toHaveTextContent(/recalculada/i)
  })

  it('shows unavailable score, stale flags and pending/provisional/incomplete states without zeros', async () => {
    setupFetch({
      score: makeScore({
        status: 'not_available',
        score_percentile: null,
        label: null,
        contributions_ridge: null,
        data_quality: { not_available_reasons: ['last_hour_lacks_trades'] },
      }),
      trades: makeTrades({
        status: 'stale',
        open: [makeOpenTrade({
          entry_price: null,
          average_entry: null,
          gross_percent: null,
          funding_percent: null,
          unrealized_percent_of_capital: null,
          pending_execution_price: true,
          entry_provisional: true,
          average_entry_provisional: true,
          funding_complete: false,
          reason: 'no_current_price',
          additions: [{ ts: '2026-12-24T16:05:00Z', price: null, exposure_before: 0.1, exposure_after: 0.2, added: 0.1, provisional: true }],
        })],
      }),
    })
    renderPage('/modelo')
    await screen.findByTestId('model-page')
    expect(screen.getByTestId('score-card')).toHaveTextContent(/Sin puntaje/i)
    expect(screen.getByTestId('score-card')).toHaveTextContent(/no tiene trades/i)
    expect(screen.queryByTestId('score-value')).toBeNull()

    const open = screen.getByTestId('open-position-card')
    expect(open).toHaveTextContent(/Precio pendiente/i)
    expect(open).toHaveTextContent(/Provisional/i)
    expect(open).toHaveTextContent(/Funding incompleto/i)
    expect(open).toHaveTextContent(/sin precio actual/i)
    expect(open.textContent).not.toMatch(/0,00/)
    expect(screen.getByTestId('stale-trades')).toBeInTheDocument()
  })

  it('keeps other endpoints when one fails and keeps last good data with a stale mark', async () => {
    vi.useFakeTimers()
    const c = setupFetch()
    renderPage('/modelo')
    await flush(0)
    expect(screen.getByTestId('score-value')).toBeInTheDocument()
    expect(screen.getByTestId('open-position-card')).toHaveTextContent('49.435,3')

    c.resultsError = 'servicio caído'
    c.tradesError = 'servicio caído'
    await flush(60_000)
    expect(screen.getByTestId('stale-trades')).toBeInTheDocument()
    expect(screen.getByTestId('open-position-card')).toHaveTextContent('49.435,3')
    expect(screen.getByTestId('score-value')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('link', { name: 'Resultados' }))
    await flush(0)
    expect(screen.getByTestId('stale-results')).toBeInTheDocument()
    expect(screen.getByTestId('backtesting-block')).toHaveTextContent('2024–26 con DOM')

    cleanup()
    setupFetch({ resultsError: 'sin resultados' })
    renderPage('/modelo?tab=resultados')
    await flush(0)
    expect(screen.getByTestId('backtesting-block')).toHaveTextContent(/Sin resultados de backtesting/i)
    expect(screen.getByTestId('live-simulated-block')).toHaveTextContent('Todavía no hay operaciones cerradas')
  })

  it('polls every 60 s only while visible and commits at most one render per poll', async () => {
    vi.useFakeTimers()
    const c = setupFetch()
    const onRender = vi.fn()
    render(
      <MemoryRouter initialEntries={['/modelo']}>
        <Profiler id="model-page" onRender={onRender}>
          <ModelPage />
        </Profiler>
      </MemoryRouter>,
    )
    // The paper state has its own 30 s poll: count only the model reads here.
    const modelCalls = () => c.fetchMock.mock.calls.filter(([url]) => !String(url).includes('/paper-')).length
    await flush(0)
    expect(modelCalls()).toBe(4)
    const before = onRender.mock.calls.length
    await flush(60_000)
    expect(modelCalls()).toBe(8)
    expect(onRender.mock.calls.length - before).toBeLessThanOrEqual(3) // one model commit and two paper state reads

    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' })
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    const hiddenCalls = modelCalls()
    await flush(180_000)
    expect(modelCalls()).toBe(hiddenCalls)

    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    await flush(0)
    expect(modelCalls()).toBe(hiddenCalls + 4)
  })

  it('renders backtesting and live simulated apart, no closed trades, sample rule and trade filter', async () => {
    setupFetch({ trades: makeTrades({ closed: [] }) })
    renderPage('/modelo?tab=resultados')
    const bt = await screen.findByTestId('backtesting-block')
    const live = screen.getByTestId('live-simulated-block')
    expect(bt).toBeInTheDocument()
    expect(live).toBeInTheDocument()
    await waitFor(() => expect(live).toHaveTextContent('Todavía no hay operaciones cerradas'))
    await waitFor(() => expect(bt).toHaveTextContent('2024–26 con DOM'))
    expect(bt).toHaveTextContent('2018–19 spot · sin DOM')
    expect(bt).toHaveTextContent('2021–23 sin DOM')
    expect(bt).toHaveTextContent('2024–26 con DOM')
    expect(bt).toHaveTextContent('221')
    expect(bt).toHaveTextContent('1,65')
    expect(bt).toHaveTextContent(/results\/multi_signal\/report/)
    expect(bt).toHaveTextContent(/25\/12\/2026|25\/12 14:00 UTC/)
    expect(bt).not.toHaveTextContent('En vivo (simulado)')

    // Filter backtesting trades by side
    expect(screen.getByTestId('trade-count')).toHaveTextContent('Mostrando 2 de 2 operaciones')
    await userEvent.click(screen.getByRole('button', { name: 'Largos' }))
    expect(screen.getByTestId('trade-count')).toHaveTextContent('Mostrando 1 de 2 operaciones')
    await userEvent.click(screen.getByRole('button', { name: 'Cortos' }))
    expect(screen.getByTestId('trade-count')).toHaveTextContent('Mostrando 1 de 2 operaciones')
    await userEvent.click(screen.getByRole('button', { name: 'Todas' }))
    expect(screen.getByTestId('trade-count')).toHaveTextContent('Mostrando 2 de 2 operaciones')
  })

  it('hides ratios below 10 closed trades and computes live simulated metrics otherwise', async () => {
    setupFetch({ trades: makeTrades({ closed: Array.from({ length: 5 }, (_, i) => makeClosedTrade(i, i % 2 ? -0.5 : 1)) }) })
    renderPage('/modelo?tab=resultados')
    const live = await screen.findByTestId('live-simulated-block')
    await waitFor(() => expect(live).toHaveTextContent('muestra insuficiente'))
    expect(live).toHaveTextContent('muestra insuficiente')
    expect(live).toHaveTextContent('5')

    cleanup()
    const results = [1, -1, 2, -1, 1, -0.5, 1, -0.5, 1, 1]
    setupFetch({ trades: makeTrades({ closed: results.map((r, i) => makeClosedTrade(i, r)) }) })
    renderPage('/modelo?tab=resultados')
    const live2 = await screen.findByTestId('live-simulated-block')
    await waitFor(() => expect(live2).toHaveTextContent('2,33'))
    expect(live2).not.toHaveTextContent('muestra insuficiente')
    expect(live2).toHaveTextContent('2,33')
    expect(live2).toHaveTextContent('60,00')
    expect(live2).toHaveTextContent('las operaciones simuladas que ya cerraron')
    expect(live2).not.toHaveTextContent('/api/hourly-flow/model-trades')
  })

  it('shows normal/inusual only against available history with the comparison stated', async () => {
    setupFetch()
    renderPage('/modelo?tab=decisiones')
    const inputs = await screen.findByTestId('inputs-card')
    expect(inputs).toHaveTextContent('Inusual')
    expect(inputs).toHaveTextContent(/contra las 30 horas/)
    expect(inputs).toHaveTextContent('Normal')
  })

  it('shows side-specific exit thresholds with strict boundaries and no guessed rule counts', async () => {
    setupFetch()
    renderPage('/modelo?tab=operacion')
    const card = (await screen.findByRole('heading', { name: 'Qué haría salir' })).closest('section')!
    // default open trade is long 2.1 %
    expect(card).toHaveTextContent('Puntaje < 40')
    expect(card).toHaveTextContent('40 ≤ puntaje < 50')
    expect(card).toHaveTextContent('50 ≤ puntaje < 60')
    expect(card).toHaveTextContent('Puntaje ≥ 60')
    expect(card).toHaveTextContent(/salen todas las reglas largas/)
    expect(card).toHaveTextContent(/salida 60 y 50/)
    expect(card).toHaveTextContent(/siguen todas las reglas largas/)
    expect(card).toHaveTextContent(/pueden entrar reglas cortas/)
    expect(card).toHaveTextContent(/sigue largo 2,1 %/)
    expect(card).not.toHaveTextContent(/sigue largo Largo/i)
    expect(card).not.toHaveTextContent(/salen las 12 reglas \(para el corto\)/)
    expect(card.textContent).not.toMatch(/salen \d+ reglas|siguen \d+ reglas/)
    expect(card).toHaveTextContent(/no viene en la API|La API entrega/)
    expect(card.textContent).not.toMatch(/UTC UTC/)
    expect(screen.getByTestId('model-page').textContent).not.toMatch(/UTC UTC/)

    cleanup()
    setupFetch({
      trades: makeTrades({ open: [makeOpenTrade({ side: 'short', exposure: -0.488 })] }),
      score: makeScore({ target_exposure: -0.488, previous_exposure: -0.488 }),
    })
    renderPage('/modelo?tab=operacion')
    const shortCard = (await screen.findByRole('heading', { name: 'Qué haría salir' })).closest('section')!
    expect(shortCard).toHaveTextContent('Puntaje > 60')
    expect(shortCard).toHaveTextContent('50 < puntaje ≤ 60')
    expect(shortCard).toHaveTextContent('40 < puntaje ≤ 50')
    expect(shortCard).toHaveTextContent('Puntaje ≤ 40')
    expect(shortCard).toHaveTextContent(/salen todas las reglas cortas/)
    expect(shortCard).toHaveTextContent(/pueden entrar reglas largas/)
    expect(shortCard).toHaveTextContent(/sigue corto 48,8 %/)
    expect(shortCard).toHaveTextContent(/supera 100 − salida/)

    cleanup()
    setupFetch({
      trades: makeTrades({ open: [] }),
      score: makeScore({ target_exposure: 0, previous_exposure: 0 }),
    })
    renderPage('/modelo?tab=operacion')
    const flatCard = (await screen.findByRole('heading', { name: 'Qué haría salir' })).closest('section')!
    expect(flatCard).toHaveTextContent('Puntaje ≤ 20')
    expect(flatCard).toHaveTextContent('Puntaje ≥ 80')
    expect(flatCard).toHaveTextContent(/entrar reglas cortas/)
    expect(flatCard).toHaveTextContent(/entrar reglas largas/)
    expect(flatCard).not.toHaveTextContent(/salen las reglas/)
  })

  it('explains the current side on the gauge and in Decisiones exit sentences', async () => {
    setupFetch()
    renderPage('/modelo')
    const scoreCard = await screen.findByTestId('score-card')
    const gaugeLine = within(scoreCard).getByTestId('gauge-side-line')
    expect(gaugeLine).toHaveTextContent(/larga/i)
    expect(gaugeLine).toHaveTextContent(/por debajo de 40\/50\/60/)

    cleanup()
    setupFetch()
    renderPage('/modelo?tab=decisiones')
    const position = (await screen.findByRole('heading', { name: 'Posición' })).closest('section')!
    expect(position).toHaveTextContent(/larga/i)
    expect(position).toHaveTextContent(/por debajo de 40\/50\/60|umbrales de salida/)
    expect(position).not.toHaveTextContent(/sale cuando cae la convicción/)
    const votes = screen.getByRole('heading', { name: 'Votos de las 12 reglas' }).closest('section')!
    expect(votes).toHaveTextContent(/salida normalizada/i)
    expect(votes).toHaveTextContent(/supera 100 − salida|por debajo de su salida/)
  })

  it('opens Decisiones with the five-step path and keeps the hour selector as one compact strip', async () => {
    setupFetch()
    renderPage('/modelo?tab=decisiones')
    const inputs = await screen.findByTestId('inputs-card')
    const estimate = screen.getByTestId('estimate-card')
    const votes = screen.getByRole('heading', { name: 'Votos de las 12 reglas' }).closest('section')!
    const position = screen.getByRole('heading', { name: 'Posición' }).closest('section')!
    const selector = screen.getByTestId('hour-selector-strip')
    expect(screen.getByRole('heading', { name: 'La nota' })).toBeInTheDocument()
    expect(inputs.compareDocumentPosition(selector) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(estimate.compareDocumentPosition(selector) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(votes.compareDocumentPosition(selector) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(position.compareDocumentPosition(selector) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    const svg = within(selector).getByTestId('history-chart-svg')
    expect(svg).toHaveAttribute('data-compact', 'true')
  })

  it('counts decisions once each and uses execution price or labelled hour price', async () => {
    const history = makeHistory()
    // index 28 carries the 25/12 04:00 decision; give it an execution price
    history.hours[28] = makeHistoryRecord(28, { execution_price: 49000 })
    setupFetch({ history })
    renderPage('/modelo?tab=operacion')
    const log = (await screen.findByRole('heading', { name: 'Decisiones cada 4 horas' })).closest('section')!
    expect(log).toHaveTextContent('8 decisiones')
    expect(log).not.toHaveTextContent('30 lecturas con decisión')
    const rows = within(log).getAllByRole('row')
    // header + 8 unique decisions
    expect(rows).toHaveLength(9)
    const execRow = rows.find((r) => r.textContent.includes('25/12 04:00'))!
    expect(execRow).toHaveTextContent('49.000,0')
    const fallbackRow = rows.find((r) => r.textContent.includes('25/12 00:00'))!
    expect(fallbackRow).toHaveTextContent('precio de la hora')
    expect(fallbackRow).toHaveTextContent('48.240,0')
  })

  it('shows recalculated hours as one shaded range and count sentence, without row badges', async () => {
    setupFetch()
    renderPage('/modelo?tab=operacion')
    await screen.findByTestId('history-chart')
    expect(screen.queryAllByTestId('recalculated-marker')).toHaveLength(0)
    const ranges = screen.getAllByTestId('recalculated-range')
    expect(ranges.length).toBeGreaterThan(0)
    expect(ranges.every((el) => el.tagName.toLowerCase() === 'line')).toBe(true)
    const word = screen.queryAllByText(/recalculad/i).map((el) => el.textContent.trim())
    expect(word.some((t) => t === 'recalculada' || t === 'recalculadas')).toBe(true)
    const log = screen.getByRole('heading', { name: 'Decisiones cada 4 horas' }).closest('section')!
    expect(log).toHaveTextContent(/1 de 30 horas recalculadas/i)
    const table = within(log).getByRole('table')
    expect(within(table).queryByText(/recalculada/i)).toBeNull()
    // mixed window: selected recalculated hour keeps a badge in the readout
    expect(screen.getByTestId('selected-hour-readout')).toHaveTextContent(/recalculada/i)

    cleanup()
    const allRec = makeHistory()
    allRec.hours = allRec.hours.map((h, i) => makeHistoryRecord(i, { source: 'recalculated' }))
    setupFetch({ history: allRec })
    renderPage('/modelo?tab=operacion')
    await screen.findByTestId('history-chart')
    expect(screen.getByTestId('selected-hour-readout')).not.toHaveTextContent(/recalculada/i)
    expect(screen.getByTestId('history-chart')).toHaveTextContent(/recalculadas|recalculada/i)
    expect(screen.getByRole('heading', { name: 'Decisiones cada 4 horas' }).closest('section')).toHaveTextContent(/30 de 30 horas recalculadas/i)
  })

  it('keeps one estimate stamp, diverging contributions and constant percent spacing', async () => {
    setupFetch()
    renderPage('/modelo')
    const estimate = await screen.findByTestId('estimate-card')
    expect(within(estimate).getAllByText(/estimación, no promesa/i)).toHaveLength(1)
    const contrib = screen.getByTestId('contributions-card')
    const pos = contrib.querySelector('.mp-contrib-bar.mp-pos')!
    const neg = contrib.querySelector('.mp-contrib-bar.mp-neg')!
    expect((pos as HTMLElement).style.left).toBe('50%')
    expect((neg as HTMLElement).style.right).toBe('50%')
    expect(screen.getByTestId('selected-hour-readout')).toHaveTextContent('+0,19 %')
    expect(screen.getByTestId('model-page').textContent).not.toMatch(/\d%|\d,%/)
    expect(screen.getByTestId('model-page').textContent).not.toMatch(/UTC UTC/)
  })

  it('removes the inner RTB · FLOW brand and keeps mode next to the tabs on the left', async () => {
    setupFetch()
    renderPage('/modelo')
    await screen.findByTestId('model-page')
    const topbar = document.querySelector('.mp-topbar')!
    expect(topbar).not.toHaveTextContent('RTB · FLOW')
    expect(topbar).toHaveTextContent('MAREA')
    const tabs = topbar.querySelector('.mp-tabs')!
    const modes = topbar.querySelector('.mp-modes')!
    expect(tabs.compareDocumentPosition(modes) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(topbar.textContent.indexOf('MAREA')).toBeLessThan(topbar.textContent.indexOf('En vivo'))
  })

  it('measures the real chart width with fixed heights and a compact variant', async () => {
    vi.stubGlobal('ResizeObserver', undefined)
    setupFetch()
    const first = renderPage('/modelo')
    await screen.findByTestId('history-chart')
    const host = screen.getByTestId('history-chart')
    const svg = screen.getByTestId('history-chart-svg')
    const heightAt800 = Number(svg.getAttribute('height'))
    expect(heightAt800).toBeGreaterThanOrEqual(470)
    expect(heightAt800).toBeLessThanOrEqual(540)
    const rectSpy = vi.spyOn(host, 'getBoundingClientRect').mockReturnValue({ width: 1200, height: 0, top: 0, left: 0, right: 1200, bottom: 0, x: 0, y: 0, toJSON() {} } as DOMRect)
    await act(async () => { window.dispatchEvent(new Event('resize')) })
    await waitFor(() => expect(Number(screen.getByTestId('history-chart-svg').getAttribute('width'))).toBe(1200))
    expect(Number(screen.getByTestId('history-chart-svg').getAttribute('height'))).toBe(heightAt800)
    rectSpy.mockReturnValue({ width: 600, height: 0, top: 0, left: 0, right: 600, bottom: 0, x: 0, y: 0, toJSON() {} } as DOMRect)
    await act(async () => { window.dispatchEvent(new Event('resize')) })
    await waitFor(() => expect(Number(screen.getByTestId('history-chart-svg').getAttribute('width'))).toBe(600))
    expect(Number(screen.getByTestId('history-chart-svg').getAttribute('height'))).toBe(heightAt800)
    first.unmount()

    cleanup()
    setupFetch()
    renderPage('/modelo?tab=decisiones')
    const compact = await screen.findByTestId('history-chart-svg')
    expect(compact).toHaveAttribute('data-compact', 'true')
    expect(Number(compact.getAttribute('height'))).toBeLessThan(heightAt800)
    const compactScoreLabels = Array.from(compact.querySelectorAll('[data-testid="score-tick-label"]')).map((el) => el.textContent)
    expect(compactScoreLabels).toEqual(['0', '20', '50', '80', '100'])
  })

  it('draws entry and addition markers inside the chart window', async () => {
    setupFetch({
      trades: makeTrades({
        open: [makeOpenTrade({
          entry_ts: '2026-12-24T01:05:00Z',
          entry_price: 48500,
          additions: [{
            ts: '2026-12-24T16:05:00Z',
            price: 49200,
            exposure_before: 0.020792,
            exposure_after: 0.063285,
            added: 0.042493,
            provisional: false,
          }],
        })],
      }),
    })
    renderPage('/modelo?tab=operacion')
    const chart = await screen.findByTestId('history-chart')
    await waitFor(() => expect(within(chart).getAllByTestId('chart-event-marker')).toHaveLength(2))
    expect(within(chart).getAllByTestId('chart-event-line')).toHaveLength(2)
  })

  it('shows Spanish decision status and singular or plural rule counts', async () => {
    setupFetch()
    renderPage('/modelo?tab=decisiones')
    const position = (await screen.findByRole('heading', { name: 'Posición' })).closest('section')!
    expect(position).toHaveTextContent('aplicada')
    expect(position).not.toHaveTextContent(/applied/i)
    const votes = screen.getByRole('heading', { name: 'Votos de las 12 reglas' }).closest('section')!
    expect(votes).toHaveTextContent('1 larga · 0 cortas · 11 planas')
    expect(votes).not.toHaveTextContent('1 largas')

    cleanup()
    setupFetch()
    renderPage('/modelo')
    expect(await screen.findByTestId('score-card')).toHaveTextContent('1 larga · 0 cortas · 11 planas')
    expect(screen.getByTestId('score-card')).not.toHaveTextContent('1 largas')
  })

  it('lists only decisions inside the displayed window', async () => {
    const base = makeHistory()
    // Shift the 30-hour window one hour later: the first decision (00:00) is now outside.
    base.hours = base.hours.map((_, i) => makeHistoryRecord(i + 1))
    setupFetch({ history: base })
    renderPage('/modelo?tab=operacion')
    const log = (await screen.findByRole('heading', { name: 'Decisiones cada 4 horas' })).closest('section')!
    expect(log).toHaveTextContent('7 decisiones')
    expect(log).not.toHaveTextContent('24/12 00:00')
    expect(log).toHaveTextContent('25/12 04:00')
    expect(log).toHaveTextContent('25/12 00:00')
  })

  it('renders every Results block from exporter output and labels sources per period', async () => {
    const exporter = makeResults({
      source: 'results/multi_signal/report/{metrics.json,ui_data.json}',
      backtesting: {
        ...makeResults().backtesting,
        source: 'results/multi_signal/full_replay/stats.json',
        main_source: 'Nautilus',
        generated_at: '2026-12-25T16:58:35+00:00',
        periods: {
          source: 'results/multi_signal/full_replay/stats.json',
          generated_at: '2026-12-25T16:58:35+00:00',
          items: [
            {
              id: 'spot_2018_2019', label: '2018–19 spot · sin DOM', short_label: '2018–19', has_dom: false, market: 'spot',
              methodology: 'cálculo de investigación', source: 'metrics.json#S', generated_at: '2026-12-25T14:00:00Z',
              metrics: { trades: 192, pf: 1.62, wr: 55.73, dd: 11.32, anual: 20.71, sharpe: 1.27, racha_perd: 5, estanc_dias: 120, estanc_fin: '2019-10-02' },
            },
            {
              id: 'nodom_2021_2023', label: '2021–23 sin DOM', short_label: '2021–23', has_dom: false, market: 'perp',
              methodology: 'Nautilus', source: 'results/multi_signal/full_replay/stats.json#versions.P1', generated_at: '2026-12-25T16:58:35+00:00',
              metrics: { trades: 171, pf: 2.04, wr: 47.95, dd: 14.0, anual: 22.0, sharpe: 1.5, racha_perd: 6, estanc_dias: 215, estanc_fin: '2023-01-19' },
            },
            {
              id: 'dom_2024_2026', label: '2024–26 con DOM', short_label: '2024–26', has_dom: true, market: 'perp',
              methodology: 'Nautilus', source: 'results/multi_signal/full_replay/stats.json#versions.P2', generated_at: '2026-12-25T16:58:35+00:00',
              metrics: { trades: 221, pf: 1.66, wr: 47.06, dd: 25.18, anual: 19.45, sharpe: 1.326, racha_perd: 9, estanc_dias: 559, estanc_fin: '2026-11-12', gan_media: 1.39, perd_media: -0.75 },
            },
          ],
        },
        equity: {
          source: 'results/multi_signal/full_replay/P2/daily.csv',
          generated_at: '2026-12-25T16:58:35+00:00',
          series: [['2024-01-01', 0.0, 0.0], ['2024-01-02', 0.5, 0.0], ['2024-01-03', 1.1, 0.2]],
        },
        drawdown: {
          source: 'results/multi_signal/full_replay/P2/daily.csv',
          generated_at: '2026-12-25T16:58:35+00:00',
          series: [['2024-01-01', 0.0], ['2024-01-03', 0.2]],
        },
        monthly: {
          source: 'results/multi_signal/full_replay/stats.json#versions.P2.total.monthly',
          generated_at: '2026-12-25T16:58:35+00:00',
          series: [['2024-01', -0.3], ['2024-02', 3.0], ['2024-03', -4.2]],
        },
        trades: {
          source: 'results/multi_signal/report/ui_data.json#trades_last',
          generated_at: '2026-12-25T14:00:00Z',
          total: 221,
          items: makeResults().backtesting.trades.items,
        },
      },
      full_replay: {
        source: 'results/multi_signal/full_replay/stats.json',
        generated_at: '2026-12-25T16:58:35+00:00',
        data: {
          schema: 'btc_multi_signal_full_replay_stats_v1',
          research_only: true,
          versions: {
            P1: { model: 'P1_no_DOM', window: { start: '2021-01-01', end_exclusive: '2024-01-01' }, total: { trades: { trades: 171 }, total_return_simple_pct: 67.0, annual_return_simple_pct: 22.0, sharpe: 1.5, max_drawdown_pct: 14.0, stagnation_days: 215, stagnation_end: '2023-01-19' } },
            P2: { model: 'P2_v1_DOM', window: { start: '2024-01-01', end_exclusive: '2026-12-15' }, total: { trades: { trades: 221 }, total_return_simple_pct: 57.5, annual_return_simple_pct: 19.45, sharpe: 1.326, max_drawdown_pct: 25.18, stagnation_days: 559, stagnation_end: '2026-11-12' } },
          },
        },
      },
    })
    setupFetch({ results: exporter })
    renderPage('/modelo?tab=resultados')
    const bt = await screen.findByTestId('backtesting-block')
    expect(screen.getByTestId('period-methodology-spot_2018_2019')).toHaveTextContent('cálculo de investigación')
    expect(screen.getByTestId('period-methodology-nodom_2021_2023')).toHaveTextContent('Nautilus')
    expect(screen.getByTestId('period-methodology-dom_2024_2026')).toHaveTextContent('Nautilus')
    for (const n of ['192', '171', '221', '1,62', '2,04', '1,66', '55,73 %', '47,95 %', '47,06 %', '25,18 %', '19,45 %']) {
      expect(bt).toHaveTextContent(n)
    }
    expect(bt).toHaveTextContent('Ganancia mensual por año')
    expect(bt).toHaveTextContent('-4,20 %')
    expect(bt).toHaveTextContent('Operaciones del backtesting')
    expect(bt).toHaveTextContent('Mostrando 2 de 2')
    const replay = screen.getByTestId('full-replay-block')
    expect(replay).toHaveTextContent('Replay Nautilus completo')
    expect(replay).toHaveTextContent('P1 · 2021–23 sin DOM')
    expect(replay).toHaveTextContent('P2 · 2024–26 con DOM')
    expect(replay).toHaveTextContent('171')
    expect(replay).toHaveTextContent('221')
    expect(screen.getByTestId('live-simulated-block')).toBeInTheDocument()
  })

  it('uses the full Nautilus period for the warning and the period selector for curve, months and trades', async () => {
    setupFetch({ results: makeNautilusResults() })
    renderPage('/modelo?tab=resultados')
    const bt = await screen.findByTestId('backtesting-block')

    // Warning uses the whole 2024–26 period (221 trades): total, ten best, the rest.
    expect(bt).toHaveTextContent('221 operaciones')
    expect(bt).toHaveTextContent(/\+57,51 %/)
    expect(bt).toHaveTextContent(/\+71,77 %/)
    expect(bt).toHaveTextContent(/-14,26 %/)
    expect(bt).not.toHaveTextContent(/mejores 4/)
    expect(bt).not.toHaveTextContent(/últimas 25/)

    // Default period is 2024–26 con DOM.
    const selector = screen.getByTestId('period-selector')
    expect(within(selector).getByRole('button', { name: '2024–26 con DOM' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('backtesting-equity-chart')).toHaveAttribute('data-period', 'dom_2024_2026')
    expect(bt).toHaveTextContent('-0,30 %')
    expect(screen.getByTestId('trade-count')).toHaveTextContent('Mostrando 221 de 221')

    // Switching to 2021–23 drives its own curve, months and trades (never joined).
    await userEvent.click(within(selector).getByRole('button', { name: '2021–23 sin DOM' }))
    expect(screen.getByTestId('backtesting-equity-chart')).toHaveAttribute('data-period', 'nodom_2021_2023')
    expect(bt).toHaveTextContent('10,50 %')
    expect(bt).not.toHaveTextContent('-0,30 %')
    expect(screen.getByTestId('trade-count')).toHaveTextContent('Mostrando 2 de 2')
    expect(within(screen.getByTestId('backtesting-trades')).getByText('Largo')).toBeInTheDocument()

    // 2018–19 only has research metrics: no curve, monthly table or trades are invented.
    await userEvent.click(within(selector).getByRole('button', { name: '2018–19 spot · sin DOM' }))
    expect(screen.queryByTestId('backtesting-equity-chart')).toBeNull()
    expect(bt).toHaveTextContent(/Sin serie de equidad disponible/i)
    expect(bt).toHaveTextContent('192 operaciones; el detalle no está disponible para este período')
    expect(bt).not.toHaveTextContent('0 de 0 operaciones')
    expect(screen.queryByTestId('trade-count')).toBeNull()
  })

  it('draws a larger percent equity chart with its own drawdown panel and shaded stagnation', async () => {
    setupFetch({ results: makeNautilusResults() })
    renderPage('/modelo?tab=resultados')
    await screen.findByTestId('backtesting-block')
    const host = screen.getByTestId('backtesting-equity-chart')
    const svg = within(host).getByTestId('model-equity-svg')
    expect(Number(svg.getAttribute('height'))).toBeGreaterThanOrEqual(340)
    expect(within(host).getByTestId('equity-panel')).toBeInTheDocument()
    expect(within(host).getByTestId('drawdown-panel')).toBeInTheDocument()
    expect(within(host).getByTestId('stagnation-band')).toBeInTheDocument()
    expect(host).toHaveTextContent(/Estancamiento: 559 días/)
    expect(host).toHaveTextContent(/Equidad acumulada/)
    expect(host).toHaveTextContent(/Caída desde el máximo/)
    expect(host).toHaveTextContent(/0 %/)
    expect(host.textContent).not.toContain('00:00 UTC')
    expect(host.textContent).not.toContain('UTC')
  })

  it('fixes period headers, ratios and trade dates, and moves paths and English warnings into Detalle técnico', async () => {
    setupFetch({ results: makeNautilusResults() })
    renderPage('/modelo?tab=resultados')
    const bt = await screen.findByTestId('backtesting-block')

    const periodHeaders = screen.getByRole('region', { name: 'Métricas por periodo' })
    const headers = within(periodHeaders).getAllByRole('columnheader')
    expect(headers.map((h) => h.textContent).join(' | ')).not.toContain('sin DOMspot')
    expect(headers.map((h) => h.textContent).join(' | ')).not.toContain('DOMNautilus')
    expect(headers.map((h) => h.textContent).join(' | ')).not.toContain('spot · sin DOMspot')
    expect(screen.getByTestId('period-methodology-dom_2024_2026')).toHaveTextContent('Nautilus')
    expect(bt).toHaveTextContent('0,77')
    expect(bt).not.toHaveTextContent('+0,77')

    const tableWrap = screen.getByTestId('backtesting-trades')
    const tradesHeader = within(tableWrap).getByText('#')
    expect((tradesHeader.parentElement as HTMLElement).style.gridTemplateColumns).toContain('minmax(')
    const firstOpen = within(tableWrap).getAllByText(/^\d{2}\/\d{2}\/\d{4} \d{2}:\d{2}$/)[0]
    expect(firstOpen.textContent).not.toContain('UTC')

    // Friendly source visible; technical paths and stats.json block live in a closed section.
    expect(bt).toHaveTextContent('Fuente: Nautilus, 25/12/2026')
    const details = screen.getByTestId('technical-details')
    expect(details.tagName.toLowerCase()).toBe('details')
    expect(details).not.toHaveAttribute('open')
    expect(within(details).getByText('Detalle técnico')).toBeInTheDocument()
    expect(within(details).getByTestId('full-replay-block')).toBeInTheDocument()
    expect(within(details).getByTestId('full-replay-block')).toHaveTextContent('Replay Nautilus completo')
    const visibleNotes = Array.from(bt.querySelectorAll('.mp-note')).filter((el) => !details.contains(el))
    for (const note of visibleNotes) {
      expect(note.textContent).not.toMatch(/results\/multi_signal|stats\.json|ui_data\.json/)
    }
    expect(within(bt).queryByText(/Research only/)).toBeNull()
    expect(within(bt).queryByText(/not approved for/i)).toBeNull()
  })

  it('shows the missing common statistics with Spanish one-line explanations in Todas las métricas', async () => {
    setupFetch({ results: makeNautilusResults() })
    renderPage('/modelo?tab=resultados')
    await screen.findByTestId('backtesting-block')
    const allMetrics = screen.getByText('Todas las métricas de cada periodo').closest('details')!
    const text = allMetrics.textContent
    for (const label of [
      'Sortino', 'Ganancia total', 'Ganancia compuesta', 'Mejor operación', 'Peor operación',
      'Duración media (h)', 'Duración mediana (h)', 'Largos', 'Cortos', 'PF largos', 'PF cortos',
      'Comisiones', 'Funding pagado', 'Meses positivos',
    ]) {
      expect(text).toContain(label)
    }
    expect(text).toContain('Retorno ajustado por la volatilidad de las caídas')
    expect(text).toContain('Resultado acumulado en % del capital')
    expect(text).toContain('Comisiones pagadas, en % del capital')
    expect(text).toContain('Funding neto pagado')
    expect(text).toContain('9,07 %')
    expect(text).toContain('-1,32 %')
  })

  it('takes the equity note cost from each period instead of a shared 6,5 bps constant', async () => {
    setupFetch({ results: makeNautilusResults() })
    renderPage('/modelo?tab=resultados')
    const bt = await screen.findByTestId('backtesting-block')
    expect(bt).toHaveTextContent('comisión 0,055 % por lado y funding incluidos')
    expect(bt).not.toHaveTextContent('6,5 bps')
    const selector = screen.getByTestId('period-selector')
    await userEvent.click(within(selector).getByRole('button', { name: '2021–23 sin DOM' }))
    expect(bt).toHaveTextContent('comisión 0,055 % por lado y funding incluidos')
    expect(bt).not.toHaveTextContent('6,5 bps')
    await userEvent.click(within(selector).getByRole('button', { name: '2018–19 spot · sin DOM' }))
    expect(bt).toHaveTextContent('comisión 0,065 % por lado, sin funding (spot)')
    expect(bt).not.toHaveTextContent('0,065 % por lado y funding incluidos')
    expect(bt).not.toHaveTextContent('6,5 bps')

    // A legacy payload without cost data must not invent a shared 6,5 bps rate.
    cleanup()
    setupFetch({ results: makeResults() })
    renderPage('/modelo?tab=resultados')
    const legacy = await screen.findByTestId('backtesting-block')
    expect(legacy).not.toHaveTextContent('6,5 bps')
  })

  it('uses plain wording in trades and live simulated copy without endpoint name or article', async () => {
    setupFetch({ results: makeNautilusResults() })
    renderPage('/modelo?tab=resultados')
    const bt = await screen.findByTestId('backtesting-block')
    expect(bt).toHaveTextContent('Operaciones según Nautilus')
    expect(bt).not.toHaveTextContent('Operaciones del Nautilus')
    const live = screen.getByTestId('live-simulated-block')
    expect(live).toHaveTextContent('Calculado con las operaciones simuladas que ya cerraron')
    expect(live).not.toHaveTextContent('/api/hourly-flow/model-trades')
  })

  it('shows a clear missing-endpoint message only in the backtesting block', async () => {
    const results = [1, -1, 2, -1, 1, -0.5, 1, -0.5, 1, 1]
    const closed = results.map((r, i) => makeClosedTrade(i, r))
    setupFetch({ results: null, trades: makeTrades({ closed }) })
    renderPage('/modelo?tab=resultados')
    const bt = await screen.findByTestId('backtesting-block')
    expect(bt).toHaveTextContent(/No se pudieron cargar los resultados de backtesting/i)
    expect(bt).toHaveTextContent(/model-results/)
    const live = screen.getByTestId('live-simulated-block')
    await waitFor(() => expect(live).toHaveTextContent('2,33'))
    expect(live).not.toHaveTextContent(/No se pudieron cargar los resultados de backtesting/i)
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

describe('MAREA', () => {
  const stubPaper = (fx: any) => {
    const fetchMock = vi.fn(async (url: string) => {
      const u = String(url)
      const id = u.endsWith('account=B') ? 'B' : 'A'
      const body = u.includes('/paper-status') ? fx.status
        : u.includes('/paper-trades') ? fx.trades[id]
          : u.includes('/paper-equity') ? fx.equity[id] : null
      if (!body) return { ok: false, status: 404, json: async () => ({ detail: 'Not Found' }) }
      return { ok: true, status: 200, json: async () => body }
    })
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }
  const modes = () => within(screen.getByRole('group', { name: 'Modo de operación' }))

  it('is called MAREA and keeps the technical name inside Detalle técnico', async () => {
    setupFetch()
    renderPage('/modelo')
    await screen.findByTestId('selected-hour-readout')
    expect(document.title).toBe('MAREA')
    expect(document.querySelector('.mp-brand')).toHaveTextContent('MAREA')
    const page = screen.getByTestId('model-page').cloneNode(true) as HTMLElement
    const detail = Array.from(page.querySelectorAll('details')).find((d) => d.querySelector('summary')?.textContent === 'Detalle técnico')!
    expect(detail).toHaveTextContent('btc_multi_signal_v1')
    detail.remove()
    expect(page.textContent).not.toMatch(/btc_multi_signal|Modelo multifactor/)
  })

  it('opens the Paper tab and marks Paper active only when an account runs', async () => {
    stubPaper(paperRunning)
    renderPage('/modelo?tab=paper')
    expect(await screen.findByTestId('paper-money-A')).toHaveTextContent('10.085,40 USDT')
    expect(screen.getByRole('link', { name: 'Paper' })).toHaveAttribute('aria-current', 'page')
    expect(modes().getByRole('button', { name: /Paper/ })).toHaveAttribute('aria-pressed', 'true')
    expect(modes().getByRole('button', { name: /Informativo/ })).toHaveAttribute('aria-pressed', 'true')
    expect(modes().getByRole('button', { name: /Real/ })).toBeDisabled()
  })

  it('says apagado in the mode switch before the first start', async () => {
    stubPaper(paperNever)
    renderPage('/modelo?tab=paper')
    expect(await screen.findByText('MAREA todavía no se encendió')).toBeInTheDocument()
    const paper = modes().getByRole('button', { name: /Paper/ })
    expect(paper).toBeDisabled()
    expect(paper).toHaveTextContent('apagado')
  })
})

describe('demo data', () => {
  const urls = (mock: any) => mock.mock.calls.map((c: any) => String(c[0])).filter((u: string) => u.includes('/paper-'))
  afterEach(() => vi.unstubAllEnvs())

  it.each([
    ['running', 'paper-money-A', '10.085,40 USDT'],
    ['paused', 'paper-state-A', 'pausada'],
    ['never', 'paper-empty', 'todavía no se encendió'],
    ['closing', 'paper-state-A', 'cerrando la posición'],
  ])('shows the %s fixture in development without reading the paper endpoints', async (demo, testId, text) => {
    vi.stubEnv('DEV', true)
    const c = setupFetch()
    renderPage(`/modelo?tab=paper&demo=${demo}`)
    await waitFor(() => expect(screen.getByTestId(testId)).toHaveTextContent(text))
    expect(screen.getByText('Datos de demostración')).toBeInTheDocument()
    expect(urls(c.fetchMock)).toEqual([])
    await userEvent.click(screen.getByRole('link', { name: 'En vivo' }))
    expect(screen.getByTestId('location')).toHaveTextContent(`demo=${demo}`)
    expect(screen.getByText('Datos de demostración')).toBeInTheDocument()
  })

  it('cannot be activated outside development', async () => {
    vi.stubEnv('DEV', false)
    const c = setupFetch()
    renderPage('/modelo?tab=paper&demo=running')
    await screen.findByTestId('paper-status-error')
    expect(screen.queryByText('Datos de demostración')).toBeNull()
    expect(screen.getByTestId('paper-money-A')).not.toHaveTextContent('10.085,40')
    expect(urls(c.fetchMock).some((u: string) => u.includes('paper-status'))).toBe(true)
  })
})

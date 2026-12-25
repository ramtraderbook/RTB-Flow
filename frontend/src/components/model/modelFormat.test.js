import { describe, expect, it } from 'vitest'
import {
  classifyNormalInusual,
  computeLiveMetrics,
  filterTradesBySide,
  formatExposurePct,
  formatForecastPct,
  formatPriceValue,
  formatScoreValue,
  formatSide,
  formatSignedPct,
  formatPlainPct,
  formatUtcDateTime,
  exitThresholdState,
  exitLegendRows,
  gaugeSideText,
  niceTicks,
  sourceMix,
  decisionRows,
  decisionStatusLabel,
  formatRuleCounts,
  dayTicksWithoutCollision,
  mapHistoryPayload,
  mapResultsPayload,
  mapScorePayload,
  mapTradesPayload,
  reasonLabel,
  scoreReason,
  concentrationStats,
  formatUtcDateTimeNoUtc,
  resolvePeriodView,
  periodCostNote,
} from './modelFormat'

function historyRecord(hourTs, overrides = {}) {
  return {
    approved_for_trading: false,
    hour_ts: hourTs,
    source: 'live',
    generated_at: '2026-12-25T15:12:00Z',
    score_status: 'ok',
    reason: [],
    score_percentile: 55.5,
    label: 'neutral',
    price_close: 50000,
    price_high: 50500,
    price_low: 49500,
    forecasts: { '8h': 0.1, '24h': 0.2, '72h': -0.3 },
    contributions_ridge: {
      order_flow: 0.1, order_book: -0.2, positioning: 0.3,
      price_volatility: 0.0, levels: 0.05,
    },
    decision_ts: '2026-12-25T12:00:00Z',
    execution_ts: '2026-12-25T12:05:00Z',
    decision_score_percentile: 61.0,
    decision_status: 'applied',
    target_exposure: 0.02,
    previous_exposure: 0.02,
    rules: { long: 1, short: 0, flat: 11 },
    decision_model_month: '2026-12',
    model_month: '2026-12',
    inputs: {
      large_trade_delta_btc: -10, small_trade_delta_btc: -2,
      delta_ratio_24h: -0.1, dom_imbalance_1pct: 0.01,
      dom_imbalance_2pct: -0.02, open_interest: 90000,
      funding_bps: 0, top_trader_ratio: 1.5, global_ratio: 1.8,
      prior_day_vpoc: 49500, prior_day_vpoc_distance_pct: 1.01,
    },
    ...overrides,
  }
}

function trade(overrides = {}) {
  return {
    virtual: true,
    side: 'long',
    status: 'closed',
    entry_ts: '2026-12-20T00:05:00Z',
    entry_price: 100,
    average_entry: 100,
    additions: [],
    exposure: 0.5,
    close_ts: '2026-12-21T00:05:00Z',
    close_price: 101,
    gross_percent: 0.5,
    costs_percent: 0.03,
    funding_percent: 0.0,
    unrealized_percent_of_capital: null,
    result_percent_of_capital: 0.47,
    entry_pre_window: false,
    pending_execution_price: false,
    entry_provisional: false,
    average_entry_provisional: false,
    funding_complete: true,
    reason: null,
    ...overrides,
  }
}

describe('modelFormat formatting and mapping', () => {
  it('formats numbers with European format, UTC dates and null as dash never zero', () => {
    expect(formatScoreValue(62.4074)).toBe('62,4')
    expect(formatScoreValue(null)).toBe('—')
    expect(formatPriceValue(49435.3)).toBe('49.435,3')
    expect(formatPriceValue(null)).toBe('—')
    expect(formatForecastPct(0.2052)).toBe('+0,21 %')
    expect(formatForecastPct(0)).toBe('+0,00 %')
    expect(formatForecastPct(null)).toBe('—')
    expect(formatExposurePct(0.020792)).toBe('Largo 2,1 %')
    expect(formatExposurePct(-0.488)).toBe('Corto 48,8 %')
    expect(formatExposurePct(0.0049)).toBe('Sin posición')
    expect(formatExposurePct(null)).toBe('—')
    expect(formatUtcDateTime('2026-12-25T16:00:00Z')).toBe('25/12 16:00 UTC')
    expect(formatUtcDateTime('2026-12-25T16:00:00Z', { withYear: true })).toBe('25/12/2026 16:00 UTC')
    expect(formatUtcDateTime(null)).toBe('—')
    expect(formatSide('long')).toBe('Largo')
    expect(formatSide('short')).toBe('Corto')
    expect(formatSide(null)).toBe('—')
  })

  it('maps every score field and forces approved_for_trading false', () => {
    const out = mapScorePayload({
      status: 'ok',
      generated_at: '2026-12-25T16:12:09Z',
      hour_ts: '2026-12-25T16:00:00Z',
      score_percentile: 62.4074,
      label: 'neutral',
      decision_ts: '2026-12-25T16:00:00Z',
      decision_score_percentile: 62.4074,
      target_exposure: 0.020792,
      previous_exposure: 0.020792,
      rules: { long: 1, short: 0, flat: 11 },
      next_decision_ts: '2026-12-25T20:00:00Z',
      contributions_ridge: { order_flow: 0.2184, order_book: -0.3592 },
      data_quality: { not_available_reasons: [] },
      approved_for_trading: true,
    })
    expect(out.status).toBe('ok')
    expect(out.generated_at).toBe('2026-12-25T16:12:09Z')
    expect(out.hour_ts).toBe('2026-12-25T16:00:00Z')
    expect(out.score_percentile).toBe(62.4074)
    expect(out.label).toBe('neutral')
    expect(out.decision_ts).toBe('2026-12-25T16:00:00Z')
    expect(out.decision_score_percentile).toBe(62.4074)
    expect(out.target_exposure).toBe(0.020792)
    expect(out.previous_exposure).toBe(0.020792)
    expect(out.rules).toEqual({ long: 1, short: 0, flat: 11 })
    expect(out.next_decision_ts).toBe('2026-12-25T20:00:00Z')
    expect(out.contributions_ridge.order_book).toBe(-0.3592)
    expect(out.data_quality.not_available_reasons).toEqual([])
    expect(out.approved_for_trading).toBe(false)
  })

  it('maps every history field, preserves nulls and marks recalculated hours', () => {
    const out = mapHistoryPayload({
      status: 'ok',
      approved_for_trading: true,
      latest_hour_ts: '2026-12-25T15:00:00Z',
      skipped_lines: 1,
      truncated: false,
      reason: null,
      hours: [
        historyRecord('2026-12-25T14:00:00Z'),
        historyRecord('2026-12-25T15:00:00Z', {
          source: 'recalculated',
          score_percentile: null,
          label: null,
          price_close: null,
          forecasts: { '8h': null, '24h': null, '72h': null },
          inputs: { ...historyRecord('2026-12-25T15:00:00Z').inputs, large_trade_delta_btc: null },
        }),
      ],
    })
    expect(out.status).toBe('ok')
    expect(out.approved_for_trading).toBe(false)
    expect(out.latest_hour_ts).toBe('2026-12-25T15:00:00Z')
    expect(out.skipped_lines).toBe(1)
    expect(out.hours).toHaveLength(2)
    const rec = out.hours[1]
    expect(rec.source).toBe('recalculated')
    expect(rec.isRecalculated).toBe(true)
    expect(rec.hour_ts).toBe('2026-12-25T15:00:00Z')
    expect(rec.score_percentile).toBeNull()
    expect(rec.label).toBeNull()
    expect(rec.price_close).toBeNull()
    expect(rec.price_high).toBe(50500)
    expect(rec.price_low).toBe(49500)
    expect(rec.forecasts).toEqual({ h8: null, h24: null, h72: null })
    expect(rec.contributions_ridge.positioning).toBe(0.3)
    expect(rec.decision_ts).toBe('2026-12-25T12:00:00Z')
    expect(rec.execution_ts).toBe('2026-12-25T12:05:00Z')
    expect(rec.decision_score_percentile).toBe(61)
    expect(rec.decision_status).toBe('applied')
    expect(rec.target_exposure).toBe(0.02)
    expect(rec.previous_exposure).toBe(0.02)
    expect(rec.rules).toEqual({ long: 1, short: 0, flat: 11 })
    expect(rec.decision_model_month).toBe('2026-12')
    expect(rec.model_month).toBe('2026-12')
    expect(rec.inputs.large_trade_delta_btc).toBeNull()
    expect(rec.inputs.small_trade_delta_btc).toBe(-2)
    expect(rec.inputs.delta_ratio_24h).toBe(-0.1)
    expect(rec.inputs.dom_imbalance_1pct).toBe(0.01)
    expect(rec.inputs.dom_imbalance_2pct).toBe(-0.02)
    expect(rec.inputs.open_interest).toBe(90000)
    expect(rec.inputs.funding_bps).toBe(0)
    expect(rec.inputs.top_trader_ratio).toBe(1.5)
    expect(rec.inputs.global_ratio).toBe(1.8)
    expect(rec.inputs.prior_day_vpoc).toBe(49500)
    expect(rec.inputs.prior_day_vpoc_distance_pct).toBe(1.01)
  })

  it('maps trades with flags, nulls and pending/provisional/incomplete states', () => {
    const out = mapTradesPayload({
      status: 'stale',
      approved_for_trading: true,
      virtual: true,
      current_price: null,
      current_price_hour_ts: '2026-12-25T15:00:00Z',
      latest_decision_ts: '2026-12-25T12:00:00Z',
      open: [{
        virtual: true,
        side: 'short',
        status: 'open',
        entry_ts: null,
        entry_price: null,
        average_entry: null,
        additions: [{ ts: '2026-12-25T04:05:00Z', price: null, exposure_before: 0.1, exposure_after: 0.2, added: 0.1, provisional: true }],
        exposure: 0.2,
        close_ts: null,
        close_price: null,
        gross_percent: null,
        costs_percent: 0.01,
        funding_percent: null,
        unrealized_percent_of_capital: null,
        result_percent_of_capital: null,
        entry_pre_window: true,
        pending_execution_price: true,
        entry_provisional: true,
        average_entry_provisional: true,
        funding_complete: false,
        reason: 'no_current_price',
      }],
      closed: [trade()],
      decisions: 43,
      skipped_lines: 2,
      truncated: true,
      reason: 'latest_hour_stale',
    })
    expect(out.status).toBe('stale')
    expect(out.virtual).toBe(true)
    expect(out.approved_for_trading).toBe(false)
    expect(out.current_price).toBeNull()
    expect(out.current_price_hour_ts).toBe('2026-12-25T15:00:00Z')
    expect(out.latest_decision_ts).toBe('2026-12-25T12:00:00Z')
    expect(out.decisions).toBe(43)
    expect(out.skipped_lines).toBe(2)
    expect(out.truncated).toBe(true)
    expect(out.reason).toBe('latest_hour_stale')
    const open = out.open[0]
    expect(open.pending_execution_price).toBe(true)
    expect(open.entry_provisional).toBe(true)
    expect(open.average_entry_provisional).toBe(true)
    expect(open.funding_complete).toBe(false)
    expect(open.entry_price).toBeNull()
    expect(open.average_entry).toBeNull()
    expect(open.gross_percent).toBeNull()
    expect(open.funding_percent).toBeNull()
    expect(open.unrealized_percent_of_capital).toBeNull()
    expect(open.result_percent_of_capital).toBeNull()
    expect(open.reason).toBe('no_current_price')
    expect(open.entry_pre_window).toBe(true)
    expect(open.additions[0].provisional).toBe(true)
    expect(open.additions[0].price).toBeNull()
    expect(out.closed[0].result_percent_of_capital).toBe(0.47)
    expect(out.closed[0].funding_complete).toBe(true)
  })

  it('maps results blocks, sources and generation dates tolerating missing full_replay', () => {
    const out = mapResultsPayload({
      status: 'ok',
      approved_for_trading: true,
      generated_at: '2026-12-25T16:00:00Z',
      source: 'export',
      backtesting: {
        source: 'report',
        generated_at: '2026-12-25T14:00:00Z',
        periods: {
          source: 'metrics.json',
          generated_at: '2026-12-25T14:00:00Z',
          items: [
            {
              id: 'spot_2018_2019', label: '2018–19 spot · sin DOM', has_dom: false, market: 'spot',
              metrics: { trades: 192, pf: 1.62 }, source: 'metrics#S', generated_at: '2026-12-25T14:00:00Z',
            },
            {
              id: 'nodom_2021_2023', label: '2021–23 sin DOM', has_dom: false, market: 'perp',
              metrics: { trades: 171, pf: 2 }, source: 'metrics#A', generated_at: '2026-12-25T14:00:00Z',
            },
            {
              id: 'dom_2024_2026', label: '2024–26 con DOM', has_dom: true, market: 'perp',
              metrics: { trades: 221, pf: 1.65 }, source: 'metrics#B', generated_at: '2026-12-25T14:00:00Z',
            },
          ],
        },
        metrics: { source: 'metrics.json', generated_at: '2026-12-25T14:00:00Z', data: { 'A TOTAL': { trades: 171 } } },
        equity: { source: 'ui#equity', generated_at: '2026-12-25T14:00:00Z', series: [['2024-01-01', 0.15, 0.0]] },
        drawdown: { source: 'ui#equity', generated_at: '2026-12-25T14:00:00Z', series: [['2024-01-01', 0.0]] },
        monthly: { source: 'ui#monthly', generated_at: '2026-12-25T14:00:00Z', series: [['2024-01', -0.21]] },
        trades: { source: 'ui#trades', generated_at: '2026-12-25T14:00:00Z', items: [{ side: 'Corto' }], total: 221 },
        note: 'nota',
      },
      full_replay: null,
    })
    expect(out.status).toBe('ok')
    expect(out.approved_for_trading).toBe(false)
    expect(out.generated_at).toBe('2026-12-25T16:00:00Z')
    expect(out.backtesting.periods).toHaveLength(3)
    expect(out.backtesting.periods[2].label).toBe('2024–26 con DOM')
    expect(out.backtesting.periods[2].has_dom).toBe(true)
    expect(out.backtesting.periods[0].source).toBe('metrics#S')
    expect(out.backtesting.periods[0].generated_at).toBe('2026-12-25T14:00:00Z')
    expect(out.backtesting.metrics.data['A TOTAL'].trades).toBe(171)
    expect(out.backtesting.equity).toEqual([['2024-01-01', 0.15, 0.0]])
    expect(out.backtesting.drawdown).toEqual([['2024-01-01', 0.0]])
    expect(out.backtesting.monthly).toEqual([['2024-01', -0.21]])
    expect(out.backtesting.trades).toEqual([{ side: 'Corto' }])
    expect(out.backtesting.tradesTotal).toBe(221)
    expect(out.backtesting.tradesSource).toBe('ui#trades')
    expect(out.full_replay).toBeNull()
  })

  it('computes whole-period concentration with the ten best trades and the rest', () => {
    const values = [10, 9, 8, 7, 6, 5, 4, 3, 2, 1, -1, -5]
    const trades = values.map((pnl_pct) => ({ pnl_pct }))
    const out = concentrationStats(trades)
    expect(out.count).toBe(12)
    expect(out.total).toBeCloseTo(49, 10)
    expect(out.topSum).toBeCloseTo(55, 10)
    expect(out.rest).toBeCloseTo(-6, 10)
    expect(out.topCount).toBe(10)
    // Long list: still the ten best, never only four or the last 25.
    const many = Array.from({ length: 221 }, (_, i) => ({ pnl_pct: i < 10 ? 5 : (i === 10 ? -20 : -0.1) }))
    const outMany = concentrationStats(many)
    expect(outMany.count).toBe(221)
    expect(outMany.topCount).toBe(10)
    expect(outMany.topSum).toBeCloseTo(50, 10)
    expect(outMany.rest).toBeCloseTo(-41, 10)
  })

  it('formats the cost note plainly from each period and never invents one', () => {
    expect(periodCostNote({ costs: { fee_pct_per_side: 0.055, funding_included: true } }))
      .toBe('comisión 0,055 % por lado y funding incluidos')
    expect(periodCostNote({ costs: { fee_pct_per_side: 0.065, funding_included: true } }))
      .toBe('comisión 0,065 % por lado y funding incluidos')
    expect(periodCostNote({})).toBeNull()
    expect(periodCostNote({ costs: { fee_pct_per_side: null } })).toBeNull()
  })

  it('formats trade dates without the UTC suffix that used to be clipped', () => {
    expect(formatUtcDateTimeNoUtc('2026-12-10 16:00:00')).toBe('10/12/2026 16:00')
    expect(formatUtcDateTimeNoUtc('2026-12-10 16:00:00')).not.toContain('UTC')
  })

  it('maps and resolves per-period series and trades without joining periods', () => {
    const payload = mapResultsPayload({
      status: 'ok',
      backtesting: {
        periods: { items: [
          { id: 'spot_2018_2019', label: '2018–19 spot · sin DOM', has_dom: false, market: 'spot', metrics: { trades: 192 } },
          { id: 'nodom_2021_2023', label: '2021–23 sin DOM', has_dom: false, market: 'perp', metrics: { trades: 171 } },
          { id: 'dom_2024_2026', label: '2024–26 con DOM', has_dom: true, market: 'perp', metrics: { trades: 221 } },
        ] },
        equity: { source: 'p2', series: [['2024-01-01', 1, 0]] },
        drawdown: { source: 'p2', series: [['2024-01-01', 0]] },
        monthly: { source: 'p2', series: [['2024-01', 1]] },
        trades: { source: 'p2', total: 221, items: [{ id: 1 }] },
        series_by_period: {
          nodom_2021_2023: {
            equity: { source: 'p1', series: [['2021-01-01', 2, 0]] },
            drawdown: { source: 'p1', series: [['2021-01-01', 0]] },
            monthly: { source: 'p1', series: [['2021-01', 2]] },
            trades: { source: 'p1', total: 171, items: [{ id: 7 }, { id: 8 }], methodology: 'Nautilus' },
          },
          dom_2024_2026: {
            equity: { source: 'p2', series: [['2024-01-01', 1, 0]] },
            drawdown: { source: 'p2', series: [['2024-01-01', 0]] },
            monthly: { source: 'p2', series: [['2024-01', 1]] },
            trades: { source: 'p2', total: 221, items: [{ id: 1 }], methodology: 'Nautilus' },
          },
        },
      },
    })
    const mapped = payload.backtesting
    expect(mapped.seriesByPeriod.nodom_2021_2023.trades.items).toHaveLength(2)
    expect(mapped.seriesByPeriod.nodom_2021_2023.trades.total).toBe(171)
    expect(mapped.seriesByPeriod.nodom_2021_2023.equity.series).toEqual([['2021-01-01', 2, 0]])

    const p1 = resolvePeriodView(mapped, 'nodom_2021_2023')
    expect(p1.equity).toEqual([['2021-01-01', 2, 0]])
    expect(p1.monthly).toEqual([['2021-01', 2]])
    expect(p1.trades).toHaveLength(2)
    expect(p1.tradesTotal).toBe(171)

    const spot = resolvePeriodView(mapped, 'spot_2018_2019')
    expect(spot.equity).toEqual([])
    expect(spot.monthly).toEqual([])
    expect(spot.trades).toEqual([])
    expect(spot.tradesTotal).toBe(0)

    // Old payloads without series_by_period keep the main curve for the default period only.
    const legacy = mapResultsPayload({
      status: 'ok',
      backtesting: {
        periods: { items: [{ id: 'dom_2024_2026', label: '2024–26 con DOM', has_dom: true, metrics: {} }] },
        equity: { series: [['2024-01-01', 3, 0]] },
        monthly: { series: [['2024-01', 3]] },
        trades: { total: 2, items: [{ id: 2 }] },
      },
    })
    expect(resolvePeriodView(legacy.backtesting, 'dom_2024_2026').equity).toEqual([['2024-01-01', 3, 0]])
    expect(resolvePeriodView(legacy.backtesting, 'nodom_2021_2023').equity).toEqual([])
  })

  it('maps plain Spanish reasons for unavailable/stale/pending/incomplete states', () => {
    expect(scoreReason('not_available', { data_quality: { not_available_reasons: ['last_hour_lacks_trades'] } })).toMatch(/no tiene trades/i)
    expect(scoreReason('stale', {})).toMatch(/desactualizada/i)
    expect(scoreReason('missing', {})).toMatch(/sin archivo/i)
    expect(scoreReason('error', {})).toMatch(/no se pudo leer/i)
    expect(reasonLabel('no_current_price')).toMatch(/precio actual/i)
    expect(reasonLabel('no_price_available')).toMatch(/precio/i)
    expect(reasonLabel('no_price_after_pending_close')).toMatch(/precio/i)
    expect(reasonLabel('results_file_absent')).toMatch(/sin resultados/i)
    expect(reasonLabel('model_not_available_for_month')).toMatch(/modelo/i)
    expect(reasonLabel('unknown_code_xyz')).toBe('unknown_code_xyz')
  })
})

describe('side-specific exits, ticks, sources and decisions', () => {
  it('derives exit thresholds from the side with strict ms_core boundaries', () => {
    expect(exitThresholdState('long', 60).exits).toEqual([])
    expect(exitThresholdState('long', 59.999).exits).toEqual([60])
    expect(exitThresholdState('long', 50).exits).toEqual([60])
    expect(exitThresholdState('long', 49.999).exits).toEqual([50, 60])
    expect(exitThresholdState('long', 40).exits).toEqual([50, 60])
    expect(exitThresholdState('long', 39.999).exits).toEqual([40, 50, 60])
    expect(exitThresholdState('long', 20).entryShort).toBe(true)
    expect(exitThresholdState('long', 20.001).entryShort).toBe(false)

    expect(exitThresholdState('short', 40).exits).toEqual([])
    expect(exitThresholdState('short', 40.001).exits).toEqual([60])
    expect(exitThresholdState('short', 50).exits).toEqual([60])
    expect(exitThresholdState('short', 50.001).exits).toEqual([50, 60])
    expect(exitThresholdState('short', 60).exits).toEqual([50, 60])
    expect(exitThresholdState('short', 60.001).exits).toEqual([40, 50, 60])
    expect(exitThresholdState('short', 80).entryLong).toBe(true)
    expect(exitThresholdState('short', 79.999).entryLong).toBe(false)

    expect(exitThresholdState(null, 90).exits).toEqual([])
    expect(exitThresholdState(null, 20).entryShort).toBe(true)
    expect(exitThresholdState(null, 80).entryLong).toBe(true)
  })

  it('builds side-specific legend text without guessing rule counts per exit', () => {
    const longRows = exitLegendRows('long')
    expect(longRows.map((r) => r.label)).toEqual([
      'Puntaje < 40', '40 ≤ puntaje < 50', '50 ≤ puntaje < 60', 'Puntaje ≥ 60', 'Puntaje ≤ 20',
    ])
    expect(longRows[0].text).toMatch(/salen todas las reglas largas/)
    expect(longRows[1].text).toMatch(/salida 60 y 50/)
    expect(longRows[2].text).toMatch(/salida 60/)
    expect(longRows[3].text).toMatch(/siguen todas/)
    expect(longRows[4].text).toMatch(/entrar reglas cortas/)

    const shortRows = exitLegendRows('short')
    expect(shortRows.map((r) => r.label)).toEqual([
      'Puntaje > 60', '50 < puntaje ≤ 60', '40 < puntaje ≤ 50', 'Puntaje ≤ 40', 'Puntaje ≥ 80',
    ])
    expect(shortRows[0].text).toMatch(/salen todas las reglas cortas/)
    expect(shortRows[1].text).toMatch(/salida 60 y 50/)
    expect(shortRows[2].text).toMatch(/salida 60/)
    expect(shortRows[3].text).toMatch(/siguen todas/)
    expect(shortRows[4].text).toMatch(/entrar reglas largas/)

    const flatRows = exitLegendRows(null)
    expect(flatRows.map((r) => r.entry)).toEqual(['short', 'long'])
    expect(flatRows.every((r) => r.exits.length === 0)).toBe(true)

    for (const rows of [longRows, shortRows, flatRows]) {
      expect(JSON.stringify(rows)).not.toMatch(/salen \d+ reglas/)
      expect(JSON.stringify(rows)).not.toMatch(/siguen \d+ reglas/)
    }
  })

  it('uses the same percent spacing in every model formatter', () => {
    expect(formatForecastPct(0.2052)).toBe('+0,21 %')
    expect(formatForecastPct(0)).toBe('+0,00 %')
    expect(formatForecastPct(-0.5)).toBe('-0,50 %')
    expect(formatSignedPct(1.2)).toBe('+1,20 %')
    expect(formatPlainPct(1.2)).toBe('1,20 %')
    expect(formatExposurePct(0.02)).toBe('Largo 2,0 %')
  })

  it('computes round price ticks', () => {
    expect(niceTicks(44850, 50030, 4)).toEqual([46000, 48000, 50000])
    expect(niceTicks(62000, 68000, 4).every((v) => Math.abs(v / 1000 - Math.round(v / 1000)) < 1e-9)).toBe(true)
    expect(niceTicks(5, 5, 4)).toEqual([])
  })

  it('summarizes live/recalculated mix and groups decisions once with execution price fallback', () => {
    const mapped = mapHistoryPayload({
      status: 'ok',
      hours: [
        historyRecord('2026-12-25T12:00:00Z', { source: 'live', decision_ts: '2026-12-25T12:00:00Z', execution_price: 51000 }),
        historyRecord('2026-12-25T13:00:00Z', { source: 'recalculated', decision_ts: '2026-12-25T12:00:00Z', execution_price: 51000 }),
        historyRecord('2026-12-25T14:00:00Z', { source: 'recalculated', decision_ts: '2026-12-25T12:00:00Z', execution_price: null, price_close: 52000 }),
      ],
    }).hours
    const mix = sourceMix(mapped)
    expect(mix).toMatchObject({ total: 3, live: 1, recalculated: 2, mixed: true })
    const rows = decisionRows(mapped)
    expect(rows).toHaveLength(1)
    expect(rows[0].decision_ts).toBe('2026-12-25T12:00:00Z')
    expect(rows[0].price).toBe(51000)
    expect(rows[0].priceSource).toBe('execution')
    const fallback = decisionRows(mapped.map((h) => ({ ...h, execution_price: null })))
    expect(fallback[0].price).toBe(50000)
    expect(fallback[0].priceSource).toBe('hour')
    // A decision before the first displayed hour is outside the shown window.
    const shifted = mapped.map((h) => ({ ...h, hour_ts: h.hour_ts.replace('T12:', 'T13:').replace('T13:', 'T14:').replace('T14:', 'T15:') }))
    expect(decisionRows(shifted)).toEqual([])
  })

  it('maps decision statuses to Spanish and singular/plural rule counts', () => {
    expect(decisionStatusLabel('applied')).toBe('aplicada')
    expect(decisionStatusLabel('held_no_data')).toBe('retenida sin datos')
    expect(decisionStatusLabel(null)).toBe('—')
    expect(decisionStatusLabel('desconocido')).toBe('desconocido')
    expect(formatRuleCounts({ long: 1, short: 0, flat: 11 })).toBe('1 larga · 0 cortas · 11 planas')
    expect(formatRuleCounts({ long: 2, short: 1, flat: 0 })).toBe('2 largas · 1 corta · 0 planas')
    expect(formatRuleCounts(null)).toBe('—')
  })

  it('drops day ticks that collide with the right now label', () => {
    const kept = dayTicksWithoutCollision({
      dayTicks: [10, 20, 30],
      x: (i) => (i === 10 ? 100 : i === 20 ? 500 : 850),
      nowX: 900,
      nowLabel: '25/12 18:00 UTC',
      labelFor: () => '25/12',
    })
    expect(kept).toEqual([10, 20])
  })

  it('describes the gauge exit line from the side', () => {
    expect(gaugeSideText('long')).toMatch(/larga/i)
    expect(gaugeSideText('long')).toMatch(/por debajo de 40\/50\/60/)
    expect(gaugeSideText('short')).toMatch(/corta/i)
    expect(gaugeSideText('short')).toMatch(/supera 60\/50\/40|100 − salida/)
    expect(gaugeSideText(null)).toMatch(/sin posición/i)
    expect(gaugeSideText(null)).toMatch(/≤ 20/)
    expect(gaugeSideText(null)).toMatch(/≥ 80/)
  })
})

describe('normal/inusual only against available history', () => {
  it('requires enough history, compares against the provided window and labels it', () => {
    const values = Array.from({ length: 30 }, (_, i) => i)
    const extreme = classifyNormalInusual(values, 29)
    expect(extreme.label).toBe('Inusual')
    expect(extreme.percentile).toBeGreaterThan(95)
    expect(extreme.count).toBe(30)

    const normal = classifyNormalInusual(values, 15)
    expect(normal.label).toBe('Normal')
    expect(normal.percentile).toBeGreaterThan(5)
    expect(normal.percentile).toBeLessThan(95)

    const low = classifyNormalInusual(values, 0)
    expect(low.label).toBe('Inusual')

    const shortHistory = classifyNormalInusual([1, 2, 3], 3)
    expect(shortHistory.label).toBe('Sin referencia')
    expect(shortHistory.percentile).toBeNull()
    expect(shortHistory.count).toBe(3)

    expect(classifyNormalInusual(values, null).label).toBe('Sin referencia')
  })
})

describe('live simulated metrics from closed trades', () => {
  it('shows no closed trades state and no ratio below 10 closed trades', () => {
    const empty = computeLiveMetrics([])
    expect(empty.closedCount).toBe(0)
    expect(empty.noClosedTrades).toBe(true)
    expect(empty.insufficientSample).toBe(true)

    const few = computeLiveMetrics(Array.from({ length: 5 }, (_, i) => trade({
      result_percent_of_capital: i % 2 === 0 ? 1 : -0.5,
      close_ts: `2026-12-${String(20 + i).padStart(2, '0')}T00:00:00Z`,
    })))
    expect(few.closedCount).toBe(5)
    expect(few.noClosedTrades).toBe(false)
    expect(few.insufficientSample).toBe(true)
    expect(few.profitFactor).toBeNull()
    expect(few.winRate).toBeCloseTo(60, 6)
  })

  it('computes profit factor, win rate, averages, drawdown and stagnation for >=10 trades', () => {
    const results = [1, -1, 2, -1, 1, -0.5, 1, -0.5, 1, 1]
    const trades = results.map((r, i) => trade({
      result_percent_of_capital: r,
      close_ts: `2026-12-${String(10 + i).padStart(2, '0')}T00:00:00Z`,
    }))
    const metrics = computeLiveMetrics(trades)
    expect(metrics.closedCount).toBe(10)
    expect(metrics.knownCount).toBe(10)
    expect(metrics.insufficientSample).toBe(false)
    expect(metrics.profitFactor).toBeCloseTo(7 / 3, 6)
    expect(metrics.winRate).toBeCloseTo(60, 6)
    expect(metrics.avgWin).toBeCloseTo(7 / 6, 6)
    expect(metrics.avgLoss).toBeCloseTo(-0.75, 6)
    // cumulative: 1, 0, 2, 1, 2, 1.5, 2.5, 2, 3, 4 -> max dd 1.0
    expect(metrics.maxDrawdownPct).toBeCloseTo(1, 6)
    expect(metrics.stagnation.days).toBeGreaterThan(0)
    expect(metrics.stagnation.endTs).toBeTruthy()
  })

  it('handles unknown/incomplete trade results without inventing zero and flags them', () => {
    const trades = [
      trade({ result_percent_of_capital: null, reason: 'no_price_available', funding_complete: false }),
      ...Array.from({ length: 10 }, (_, i) => trade({
        result_percent_of_capital: 0.5,
        close_ts: `2026-12-${String(10 + i).padStart(2, '0')}T00:00:00Z`,
      })),
    ]
    const metrics = computeLiveMetrics(trades)
    expect(metrics.closedCount).toBe(11)
    expect(metrics.knownCount).toBe(10)
    expect(metrics.incompleteCount).toBe(1)
    expect(metrics.maxDrawdownPct).toBe(0)
    expect(metrics.stagnation.days).toBe(0)
  })

  it('filters trades by side in Spanish/English', () => {
    const list = [
      { side: 'long', id: 1 },
      { side: 'short', id: 2 },
      { side: 'Largo', id: 3 },
      { side: 'Corto', id: 4 },
    ]
    expect(filterTradesBySide(list, 'all').map((t) => t.id)).toEqual([1, 2, 3, 4])
    expect(filterTradesBySide(list, 'long').map((t) => t.id)).toEqual([1, 3])
    expect(filterTradesBySide(list, 'short').map((t) => t.id)).toEqual([2, 4])
  })
})

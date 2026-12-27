import { describe, expect, it } from 'vitest'
import running from './__fixtures__/paper-running.json'
import paused from './__fixtures__/paper-paused.json'
import never from './__fixtures__/paper-never-started.json'
import {
  accountState, buildComparison, dataSafetyNotes, limitRows, limitTone, percentTicks,
  lastSkip, modelFlagNotes, neverStarted, reasonText, runningState, s10Checks,
} from './paperFormat'

const A = running.status.accounts.A
const B = running.status.accounts.B
const acc = (o) => ({ ...A, ...o })

describe('paper account state', () => {
  it.each([
    [{}, 'funcionando', /normalidad/, /Nada/],
    [{ status: 'paused', pause_reason: 'manual_pause' }, 'pausada', /a mano/, /resume --account A/],
    [{ status: 'paused', pause_reason: 'day_loss_pause' }, 'pausada', /pérdida del día/, /resume --account A/],
    [{ status: 'paused', pause_reason: 'drawdown_pause' }, 'pausada', /caída desde el máximo/, /resume --account A/],
    [{ status: 'paused', pause_reason: 'position_mismatch' }, 'pausada', /posición del motor/, /Revis/],
    [{ status: 'paused', pause_reason: 'algo_nuevo' }, 'pausada', /algo_nuevo/, /resume/],
    [{ status: 'ended', end_reason: 'drawdown_end' }, 'terminada', /límite final/, /no se reanuda/],
    [{ status: 'stopped' }, 'apagada', /script de parada/, /start_model_paper\.cmd/],
    [{ status: 'stale', stale: true }, 'sin señal de vida', /90 segundos/, /start_model_paper\.cmd/],
    [{ status: 'not_available', reason: 'state_file_absent' }, 'apagada', /Nunca se encendió/, /start_model_paper\.cmd/],
    [{ status: 'error', reason: 'state_file_corrupt' }, 'sin lectura', /dañado/, /Avis/],
    [{ status: 'restoring' }, 'recuperando', /reinici/i, /Esperar/],
    [{ status: 'raro' }, 'sin lectura', /raro/, /Avis/],
  ])('maps %o', (patch, label, reason, action) => {
    const s = accountState(acc(patch), 'A')
    expect(s.label).toBe(label)
    expect(s.reason).toMatch(reason)
    expect(s.action).toMatch(action)
  })

  it('says that a paused account whose process is silent must also be started', () => {
    const s = accountState(acc({ status: 'paused', pause_reason: 'manual_pause', stale: true }), 'B')
    expect(s.action).toMatch(/start_model_paper\.cmd/)
    expect(s.action).toMatch(/--account B/)
  })

  it('reports unusable decisions and market data', () => {
    expect(dataSafetyNotes(A)).toEqual([])
    const notes = dataSafetyNotes(acc({ data_safety: { decision_status: 'stale', market_data_status: 'stale' } }))
    expect(notes.join(' ')).toMatch(/decisión utilizable/)
    expect(notes.join(' ')).toMatch(/precio de mercado/)
  })

  it('knows never started and running', () => {
    expect(neverStarted(never.status)).toBe(true)
    expect(neverStarted(running.status)).toBe(false)
    expect(runningState({ data: running.status })).toBe('activo')
    expect(runningState({ data: paused.status })).toBe('apagado')
    expect(runningState({ data: never.status })).toBe('apagado')
    expect(runningState({ data: null, error: 'x' })).toBe('sin lectura')
    expect(runningState({ data: running.status, stale: true })).toBe('sin lectura')
  })
})

describe('limit distances', () => {
  it('uses each account own thresholds', () => {
    const a = limitRows(acc({ drawdown_pct: 1.5, day_loss_pct: 0.35 }))
    expect(a.map((r) => [r.id, r.limit, r.left])).toEqual([
      ['warn', 10, 8.5], ['pause', 15, 13.5], ['end', 20, 18.5], ['day', 8, 7.65],
    ])
    const b = limitRows({ ...B, drawdown_pct: 33, day_loss_pct: 0 })
    expect(b.map((r) => [r.limit, r.left, r.reached])).toEqual([
      [20, 0, true], [30, 0, true], [40, 7, false], [16, 16, false],
    ])
  })
  it('keeps unknown as unknown', () => {
    const rows = limitRows({ ...A, limits: null, drawdown_pct: null, day_loss_pct: null })
    expect(rows.every((r) => r.limit === null && r.left === null && r.used === null)).toBe(true)
  })
})

describe('reason codes', () => {
  // Every code backend_nautilus/model_bot and the paper API can report.
  it.each([
    'missing_score', 'score_too_large', 'unreadable_score', 'invalid_json', 'missing_decision_ts',
    'missing_generated_at', 'future_decision', 'status_not_applied', 'invalid_target', 'history_missing',
    'recalculated_record', 'history_inconsistent', 'stale_publication', 'published_while_off', 'not_seen',
    'no_new_decision', 'unusable', 'not_available', 'status_paused', 'status_ended', 'status_stopped',
    'status_restoring', 'no_recent_trade', 'min_notional', 'zero_delta', 'data_safety', 'no_price',
    'merged_into_next_target', 'decision_stale', 'decision_unavailable', 'stop', 'change', 'manual_pause',
    'manual_flatten', 'day_loss_pause', 'drawdown_warn', 'drawdown_pause', 'drawdown_end',
    'position_mismatch', 'heartbeat_stale', 'state_file_absent', 'state_file_unreadable',
    'state_file_too_large', 'state_file_corrupt', 'records_too_large', 'records_unreadable',
    'records_do_not_match_position', 'price_unknown', 'no_consumed_decision', 'no_points_in_window',
    'equity_file_absent', 'equity_file_unreadable', 'history_unavailable', 'log_write_failed', 'rounds_to_zero',
    'difference_unavailable', 'difference_judged_on_account_A', 'waiting_for_data', 'no_fill_for_72h',
  ])('translates %s', (code) => {
    const text = reasonText(code)
    expect(text).not.toMatch(/sin traducir/)
    expect(text).not.toContain(code)
    expect(text.length).toBeGreaterThan(8)
  })
  it('shows the code of an unknown reason', () => {
    expect(reasonText('algo_nuevo')).toBe('motivo sin traducir (algo_nuevo)')
    expect(reasonText(null)).toBe('motivo no informado')
  })
  it('adds the reason to the data warnings', () => {
    const notes = dataSafetyNotes(acc({ data_safety: { decision_status: 'stale', decision_reason: 'no_new_decision', market_data_status: 'stale', market_data_reason: 'no_recent_trade' } }))
    expect(notes[0]).toContain(reasonText('no_new_decision'))
    expect(notes[1]).toContain(reasonText('no_recent_trade'))
  })
})

describe('S10 from the server', () => {
  const by = (checks) => Object.fromEntries(checks.map((c) => [c.id, c.state]))
  const server = (o) => acc({ s10: { decisions_ok: true, fills_ok: true, difference_ok: true, verdict: 'pass', reasons: [], ...o } })
  it('takes every state from s10, never from the counters', () => {
    expect(by(s10Checks(server({}), 'A'))).toEqual({ verdict: 'pass', decisions: 'pass', filled: 'pass', diff: 'pass' })
    expect(by(s10Checks(server({ decisions_ok: false, fills_ok: null, difference_ok: false, verdict: 'fail' }), 'A')))
      .toEqual({ verdict: 'fail', decisions: 'fail', filled: 'unknown', diff: 'fail' })
    expect(by(s10Checks(server({ verdict: 'not_yet' }), 'A')).verdict).toBe('unknown')
  })
  it('judges account B on decisions and fills only, and says so', () => {
    const diff = s10Checks(server({ difference_ok: null }), 'B').find((c) => c.id === 'diff')
    expect(diff.state).toBe('info')
    expect(diff.detail).toMatch(/solo decisiones y órdenes completadas/)
  })
  it('shows the difference and when the server computed it', () => {
    expect(s10Checks(A, 'A').find((c) => c.id === 'diff').detail).toBe('+0,27 % del capital · calculado 26/12 13:00 UTC')
  })
  it('cannot measure without s10', () => {
    expect(s10Checks(acc({ s10: null, s10_difference_pct: null }), 'A').map((c) => c.state))
      .toEqual(['unknown', 'unknown', 'unknown', 'unknown'])
  })
  it.each([
    ['decisions_not_matching:2', /^2 decisiones no coinciden/],
    ['decisions:7/25', /7 de 25 decisiones/],
    ['decisions_source_late:1', /^1 decisión publicada tarde por el modelo.*no cuenta contra el bot/],
    ['decisions_source_late:3', /^3 decisiones publicadas tarde por el modelo.*no cuentan contra el bot/],
    ['fill_rate_below_half:2/9', /2 de 9 órdenes.*menos de la mitad/],
    ['hours_with_position:3/48', /3 de 48 horas/],
    ['orders_filled:8/10', /8 de 10 órdenes.*95 %/],
    ['filled_orders:4/10', /4 de 10 órdenes/],
    ['difference_pct:-0.734', /-0,734 %.*0,5 %/],
  ])('translates %s', (code, text) => expect(reasonText(code)).toMatch(text))
})

describe('comparison with the model line', () => {
  const day = (d) => Date.UTC(2026, 11, d)
  const equity = (over) => ({
    points: [{ ts: day(2), equity: 10000 }, { ts: day(4), equity: 10100 }, { ts: day(10), equity: 10300 }],
    model_status: 'ok',
    model_points: [{ ts: day(4), result_pct: 0.5 }, { ts: day(10), result_pct: 2.5 }],
    ...over,
  })
  it('draws both against initial capital from the first shared date', () => {
    const c = buildComparison(equity(), 10000)
    expect(c.from).toBe(day(4))
    expect(c.paper.map((p) => +p.pct.toFixed(9))).toEqual([1, 3])
    expect(c.model.map((p) => p.pct)).toEqual([0.5, 2.5])
  })
  it.each([
    [{ points: [] }, 10000, /historial de equity/],
    [{ model_status: 'no_consumed_decision', model_points: [] }, 10000, /todavía no usó ninguna decisión/],
    [{ model_status: 'raro', model_points: [] }, 10000, /sin traducir \(raro\)/],
    [{ model_status: undefined, model_points: undefined }, 10000, /no informa la línea del modelo/],
    [{}, null, /capital inicial/],
  ])('says why it cannot compare', (over, capital, why) => {
    expect(buildComparison(equity(over), capital).reason).toMatch(why)
  })
})

describe('limit bar colour', () => {
  it.each([[0, 'neutral'], [0.69, 'neutral'], [0.7, 'warning'], [0.89, 'warning'], [0.9, 'negative'], [1, 'negative']])(
    '%s of the way is %s', (used, tone) => expect(limitTone(used)).toBe(tone),
  )
})

describe('percent ticks', () => {
  it.each([[0, 0], [-0.2, 0.9], [0, 0.03], [-12, 41], [0, 7], [-3.1, -0.4]])('covers %s..%s with 3 or 4 round ticks', (min, max) => {
    const ticks = percentTicks(min, max)
    expect(ticks.length).toBeGreaterThanOrEqual(3)
    expect(ticks.length).toBeLessThanOrEqual(4)
    expect(ticks[0]).toBeLessThanOrEqual(min)
    expect(ticks[ticks.length - 1]).toBeGreaterThanOrEqual(max)
  })
})

describe('closing', () => {
  it('is its own state with its reason and counts as working', () => {
    const s = accountState(acc({ status: 'closing', open_order: { order_type: 'MARKET', reason: 'manual_flatten' } }), 'A')
    expect(s.label).toBe('cerrando la posición')
    expect(s.reason).toMatch(/a mano/)
    expect(accountState(acc({ status: 'closing', open_order: null, pause_reason: 'drawdown_pause' }), 'A').reason).toMatch(/caída desde el máximo/)
    expect(accountState(acc({ status: 'closing', open_order: null, pause_reason: null, end_reason: null }), 'A').reason).toBe('Motivo no informado.')
    expect(runningState({ data: { accounts: { A: { status: 'closing' } } } })).toBe('activo')
  })
})

describe('skipped change', () => {
  const skip = (reason, target = 0.2) => ({ event: 'skip', reason, target_exposure: target })
  const b = acc({ target_exposure: 0.2, counters: { changes_skipped_minimum: 7, changes_skipped_rounding: 2 } })
  it('reports the last change only when it was skipped for size', () => {
    expect(lastSkip([skip('min_notional'), { event: 'no_target_change' }], b)).toEqual({ reason: 'min_notional', target: 0.2, count: 7 })
    expect(lastSkip([skip('rounds_to_zero')], b)).toEqual({ reason: 'rounds_to_zero', target: 0.2, count: 2 })
  })
  it('says nothing when something came after or the target changed', () => {
    expect(lastSkip([skip('min_notional'), { event: 'intent' }], b)).toBeNull()
    expect(lastSkip([skip('min_notional'), skip('data_safety')], b)).toBeNull()
    expect(lastSkip([skip('min_notional', 0.5)], b)).toBeNull()
    expect(lastSkip(undefined, b)).toBeNull()
  })
})

describe('account B texts', () => {
  it('has no fixed capital in the judgement texts', () => {
    const text = s10Checks(B, 'B').map((c) => c.detail).join(' ') + reasonText('difference_judged_on_account_A')
    expect(text).not.toMatch(/250|10\.000/)
  })
})

describe('model flags', () => {
  it('counts approximated and pending prices', () => {
    expect(modelFlagNotes(['price_approximated:1', 'price_approximated:2', 'price_pending:3'])).toEqual([
      'Precio aproximado en 2 decisiones de la línea del modelo.',
      '1 decisión sin precio todavía: no entra en la línea del modelo.',
    ])
    expect(modelFlagNotes(undefined)).toEqual([])
  })
})

describe('closing and self-recovering states', () => {
  const closing = (o) => accountState(acc({ status: 'closing', open_order: null, pause_reason: null, end_reason: null, closing: { then: 'paused', reason: 'manual_flatten', waiting: null, ...o } }), 'A')
  it('takes the close reason from closing', () => {
    expect(closing({}).reason).toBe('Cierre pedido a mano.')
  })
  it('says it waits for prices, with nothing for the owner to do', () => {
    const s = closing({ waiting: 'waiting_for_data' })
    expect(s.reason).toBe('Cierre pedido a mano. Esperando que vuelvan los precios para cerrar.')
    expect(s.action).toMatch(/Nada que hacer/)
  })
  it('pauses and resumes by itself when the records cannot be written', () => {
    const s = accountState(acc({ status: 'paused', pause_reason: 'log_write_failed' }), 'A')
    expect(s.reason).toMatch(/no se pudieron guardar los registros/i)
    expect(s.action).toMatch(/Nada que hacer.*se reanuda sola/)
    expect(s.action).not.toMatch(/resume/)
    expect(accountState(acc({ status: 'paused', pause_reason: 'log_write_failed', stale: true }), 'A').action).toMatch(/start_model_paper/)
  })
})

describe('decision and market data codes', () => {
  it.each([
    'clock_difference', 'missing_score', 'missing_decision_ts', 'missing_generated_at', 'invalid_json', 'invalid_target',
    'unreadable_score', 'score_too_large', 'status_held_no_data', 'status_paused', 'status_ended', 'status_stopped',
    'status_closing', 'status_restoring', 'no_new_decision', 'older_decision', 'target_changed', 'new_decision_waiting',
    'history_missing', 'history_inconsistent', 'published_while_off', 'waiting_first_decision', 'market_data_stale',
    'decision_stale', 'decision_unavailable', 'restart',
  ])('translates %s', (code) => {
    expect(reasonText(code)).not.toMatch(/sin traducir/)
    expect(reasonText(code)).not.toContain(code)
  })
  const notes = (safety) => dataSafetyNotes(acc({ data_safety: { decision_status: 'ok', market_data_status: 'fresh', ...safety } }))
  it('says there is nothing to do', () => {
    expect(notes({ market_data_status: 'stale', market_data_reason: 'clock_difference' })[0]).toMatch(/reloj.*Nada que hacer\.$/)
    expect(notes({ decision_status: 'missing_score', decision_reason: 'missing_score' })[0]).toMatch(/Nada que hacer\.$/)
  })
  it('does not promise that for a code it does not know', () => {
    const [note] = notes({ decision_status: 'raro', decision_reason: 'raro' })
    expect(note).toMatch(/sin traducir \(raro\)/)
    expect(note).not.toMatch(/Nada que hacer/)
  })
  it.each(['not_checked', 'waiting_first_decision', 'ok'])('explains the wait for the first decision (status %s)', (status) => {
    expect(notes({ decision_status: status, decision_reason: 'waiting_first_decision' })).toEqual([
      'Esperando la primera decisión; MAREA decide cada 4 horas y se publica unos 12 minutos después. Nada que hacer.',
    ])
  })
})

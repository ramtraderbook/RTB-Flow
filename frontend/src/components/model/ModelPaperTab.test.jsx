import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import running from './__fixtures__/paper-running.json'
import paused from './__fixtures__/paper-paused.json'
import never from './__fixtures__/paper-never-started.json'
import closing from './__fixtures__/paper-closing.json'
import ModelPaperTab from './ModelPaperTab'
import usePaperData from './usePaperData'

const entry = (data, extra = {}) => ({ data, error: null, stale: false, loaded: true, ...extra })
const props = (fx, over = {}) => ({
  paper: {
    status: entry(fx.status),
    tradesA: entry(fx.trades.A), tradesB: entry(fx.trades.B),
    equityA: entry(fx.equity.A), equityB: entry(fx.equity.B),
    ...over,
  },
  nextDecisionTs: fx.score.next_decision_ts,
})
const show = (fx, over) => render(<ModelPaperTab {...props(fx, over)} />)
const card = (section, id) => within(screen.getByTestId(`paper-${section}-${id}`))

afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals() })

describe('paper tab', () => {
  it('shows the six blocks in order, both accounts, all simulated', () => {
    show(running)
    const heads = screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent)
    expect(heads).toEqual(['Estado', 'Dinero', '¿Opera como debe?', 'Posición y órdenes', 'Curva de equity', 'Operaciones'])
    expect(screen.getAllByText('10.000 USDT sin apalancar').length).toBeGreaterThan(0)
    expect(screen.getAllByText('500 USDT por 2').length).toBeGreaterThan(0)
    expect(screen.getAllByText('Simulado').length).toBeGreaterThanOrEqual(12)
    expect(screen.queryByRole('button', { name: /encender|apagar|pausar|reanudar|cerrar|comprar|vender/i })).toBeNull()
  })

  it('maps state and money fields', () => {
    show(running)
    expect(card('state', 'A').getByText('funcionando')).toBeInTheDocument()
    expect(card('state', 'A').getByText('26/12 12:59 UTC')).toBeInTheDocument()
    const money = screen.getByTestId('paper-money-A')
    expect(money).toHaveTextContent('10.085,40 USDT')
    expect(money).toHaveTextContent('+85,40 USDT')
    expect(money).toHaveTextContent('+0,85 %')
    expect(money).toHaveTextContent('+40,18 USDT')
    expect(money).toHaveTextContent('+0,40 %')
    expect(money).toHaveTextContent('Caída desde el máximo1,50 %')
    expect(money).toHaveTextContent('faltan 8,50 puntos')
    expect(screen.getByTestId('paper-money-B')).toHaveTextContent('faltan 16,80 puntos')
  })

  it('maps position, resting order, target and next decision', () => {
    show(running)
    const pos = screen.getByTestId('paper-position-A')
    expect(pos).toHaveTextContent('Largo')
    expect(pos).toHaveTextContent('0,021 BTC')
    expect(pos).toHaveTextContent('95.620,0')
    expect(pos).toHaveTextContent('+6,10 USDT')
    expect(pos).toHaveTextContent('+20,00 %')
    expect(pos).toHaveTextContent('Compra 0,005 BTC a 95.880,0')
    expect(pos).toHaveTextContent('desde 26/12 12:12 UTC')
    expect(pos).toHaveTextContent('26/12 16:00 UTC')
    expect(screen.getByTestId('paper-position-B')).toHaveTextContent('No hay órdenes esperando')
  })

  it('shows the paused reasons, what to do and the position mismatch', () => {
    show(paused)
    expect(card('state', 'A').getByText('pausada')).toBeInTheDocument()
    expect(screen.getByTestId('paper-state-A')).toHaveTextContent('pérdida del día')
    expect(screen.getByTestId('paper-state-A')).toHaveTextContent('resume --account A')
    expect(screen.getByTestId('paper-position-B')).toHaveTextContent('Motor: 0,002 BTC')
    expect(screen.getByTestId('paper-position-A')).toHaveTextContent('Sin posición')
  })

  it('shows a clear empty state before the bot was ever started', () => {
    show(never)
    expect(screen.getByText('MAREA todavía no se encendió')).toBeInTheDocument()
    expect(screen.getByTestId('paper-empty')).toHaveTextContent('scripts\\start_model_paper.cmd')
    expect(screen.queryByTestId('paper-money-A')).toBeNull()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('shows unknown values as a dash, never as zero', () => {
    const a = { ...running.status.accounts.A, equity: null, result_pct: null, day_result_usdt: null, day_result_pct: null, last_price: null, avg_entry_price: null, initial_capital: null, drawdown_pct: null, day_loss_pct: null, counters: null }
    const status = { ...running.status, accounts: { ...running.status.accounts, A: a } }
    show(running, { status: entry(status) })
    expect(screen.getByTestId('paper-money-A').textContent).not.toMatch(/\b0,00/)
    expect(screen.getByTestId('paper-checks-A').textContent).toContain('—')
  })

  it('shows statistics, table and costs, and hides ratios under 10 trades', () => {
    show(running)
    const a = screen.getByTestId('paper-trades-A')
    expect(a).toHaveTextContent('Operaciones')
    expect(a).toHaveTextContent('13 operaciones, 1 abierta')
    expect(a.textContent).not.toMatch(/trades/i)
    expect(a).toHaveTextContent('Comisiones')
    expect(a).toHaveTextContent('4,62 USDT')
    expect(a).toHaveTextContent('0,83 USDT')
    expect(a).not.toHaveTextContent('muestra insuficiente')
    expect(screen.getByTestId('paper-trades-B')).toHaveTextContent('muestra insuficiente')
  })

  it('shows the server verdict with translated reasons and immediate closes apart', () => {
    show(running)
    const a = screen.getByTestId('paper-checks-A')
    expect(a).toHaveTextContent('Resultado')
    expect(a).toHaveTextContent('1 decisión no coincide con el modelo')
    const b = screen.getByTestId('paper-checks-B')
    expect(b).toHaveTextContent('9 de 10 órdenes')
    expect(b).toHaveTextContent('solo decisiones y órdenes completadas')
    expect(b.textContent).not.toMatch(/filled_orders|difference_judged/)
    expect(a).toHaveTextContent('Cierres inmediatos0')
  })

  it('reports late publications apart and explains accounts that do not fill', () => {
    show(running)
    const a = screen.getByTestId('paper-checks-A')
    expect(a).toHaveTextContent('Publicadas tarde por el modelo (no cuentan contra el bot)2')
    expect(a.textContent).not.toContain('2 decisiones publicadas tarde')
    cleanup()
    const s10 = { ...running.status.accounts.A.s10, fills_ok: false, verdict: 'fail', reasons: ['fill_rate_below_half:2/9', 'no_fill_for_72h'] }
    const accounts = { ...running.status.accounts, A: { ...running.status.accounts.A, s10 } }
    show(running, { status: entry({ ...running.status, accounts }) })
    const failed = screen.getByTestId('paper-checks-A')
    expect(failed).toHaveTextContent('menos de la mitad')
    expect(failed).toHaveTextContent('72 horas sin ninguna')
  })

  it('explains the minimum only on the account that buys it', () => {
    show(running)
    const note = 'Cuando el modelo pide poco, esta cuenta compra el mínimo que permite Binance.'
    expect(screen.getByTestId('paper-state-B')).toHaveTextContent(note)
    expect(screen.getByTestId('paper-state-A')).not.toHaveTextContent(note)
    expect(document.body.textContent).not.toMatch(/250 USDT|cuenta de 250/)
  })

  it('takes labels, leverage and limits from the service', () => {
    const b = { ...running.status.accounts.B, initial_capital: 800, leverage: 4, limits: { ...running.status.accounts.B.limits, end_drawdown_pct: 33 } }
    show(running, { status: entry({ ...running.status, accounts: { ...running.status.accounts, B: b } }) })
    expect(screen.getAllByText('800 USDT por 4').length).toBeGreaterThan(0)
    expect(screen.getByTestId('paper-money-B')).toHaveTextContent('Fin 33 %')
  })

  it('names an account without state by its letter', () => {
    const b = never.status.accounts.B
    show(running, { status: entry({ ...running.status, accounts: { ...running.status.accounts, B: b } }) })
    expect(screen.getAllByText('Cuenta B').length).toBeGreaterThan(0)
  })

  it('shows when the minimum was used and how many times', () => {
    show(running)
    expect(screen.getByTestId('paper-position-B')).toHaveTextContent('Usó el mínimo de Binance3 veces · la última 26/12 08:12 UTC (0,002 BTC)')
    expect(screen.getByTestId('paper-position-A')).not.toHaveTextContent('Usó el mínimo')
    cleanup()
    const b = { ...running.status.accounts.B, minimum_floor: null, counters: { ...running.status.accounts.B.counters, minimum_floor_used: 0 } }
    show(running, { status: entry({ ...running.status, accounts: { ...running.status.accounts, B: b } }) })
    expect(screen.getByTestId('paper-position-B')).toHaveTextContent('Usó el mínimo de Binancetodavía no')
  })

  it('says why an account with another configuration is stopped and what to do', () => {
    const b = { ...running.status.accounts.B, status: 'paused', pause_reason: 'config_mismatch' }
    show(running, { status: entry({ ...running.status, accounts: { ...running.status.accounts, B: b } }) })
    const state = screen.getByTestId('paper-state-B')
    expect(state).toHaveTextContent('El capital o el apalancamiento guardados no coinciden con la configuración; no opera.')
    expect(state).toHaveTextContent('model_paper_supervisor.py reset-account --account B --confirm')
    expect(state).not.toHaveTextContent('resume')
  })

  it('says why the last change was skipped', () => {
    show(running)
    expect(screen.getByTestId('paper-position-B')).toHaveTextContent('El último cambio se saltó: el modelo pide +20,00 % y la orden no llega a 50 USDT. Saltadas por este motivo: 7.')
    expect(screen.getByTestId('paper-position-A')).not.toHaveTextContent('se saltó')
    cleanup()
    show(closing)
    expect(screen.getByTestId('paper-position-B')).toHaveTextContent('el modelo pide +0,40 % y el tamaño redondea a cero (menos de 0,001 BTC). Saltadas por este motivo: 3.')
  })

  it('shows the closing state as working', () => {
    show(closing)
    expect(card('state', 'A').getByText('cerrando la posición')).toBeInTheDocument()
    expect(screen.getByTestId('paper-state-A')).toHaveTextContent('La pérdida del día llegó al límite')
  })

  it('notes approximated model prices', () => {
    show(running)
    expect(screen.getByTestId('paper-curve-B')).toHaveTextContent('Precio aproximado en 1 decisión de la línea del modelo.')
    expect(screen.getByTestId('paper-curve-A')).not.toHaveTextContent('aproximado')
  })

  it('lists the S10 checks with extra counters', () => {
    show(running)
    const a = screen.getByTestId('paper-checks-A')
    expect(a).toHaveTextContent('Decisiones iguales al modelo')
    expect(a).toHaveTextContent('No cumple')
    expect(a).toHaveTextContent('Cumple')
    expect(a).toHaveTextContent('Decisiones perdidas1')
    expect(a).toHaveTextContent('Llegaron tarde pero se usaron1')
    expect(a).toHaveTextContent('Re-publicadas2')
    expect(screen.getByTestId('paper-checks-B')).toHaveTextContent('Saltadas por el mínimo7')
  })

  it('shows closed and open trades from round_trips, funding included', () => {
    const trip = { id: 1, side: 'short', status: 'closed', opened_at: Date.UTC(2026, 11, 3, 4, 12), closed_at: Date.UTC(2026, 11, 3, 20, 12), entry_avg: 95000, exit_avg: 94000, max_size_btc: 0.031, max_exposure_pct: 29.5, additions: 2, gross_usdt: 31, fees_usdt: 1.25, funding_usdt: -0.4, net_usdt: 30.15, net_pct_initial: 0.3015 }
    const open = { ...trip, id: 2, side: 'long', status: 'open', closed_at: null, exit_avg: null, net_usdt: -7.5, net_pct_initial: -0.075 }
    show(running, { tradesA: entry({ ...running.trades.A, fills: [], round_trips: [trip, open] }) })
    const a = screen.getByTestId('paper-trades-A')
    for (const text of ['Corto', 'Largo', 'Abierta', 'Cerrada', '03/12 04:12 UTC', '03/12 20:12 UTC', '95.000,0', '94.000,0', '0,031', '29,50 %', '1,25', '-0,40', '30,15', '+0,30 %', '-7,50', '2 operaciones, 1 abierta', 'funding']) {
      expect(a).toHaveTextContent(text)
    }
    expect(a).toHaveTextContent(/Operaciones\?1Profit factor/)
  })

  it('puts the net result right after the dates and the open trade first', () => {
    show(running)
    const a = screen.getByTestId('paper-trades-A')
    const text = a.textContent
    const order = ['Lado', 'Estado', 'Entrada', 'Salida', 'Neto USDT', '% capital', 'Precio entrada'].map((h) => text.indexOf(h))
    expect(order).toEqual([...order].sort((x, y) => x - y))
    expect(order[0]).toBeGreaterThan(-1)
    expect(text.indexOf('Abierta', order[6])).toBeLessThan(text.indexOf('Cerrada', order[6]))
    expect(a.closest('.mp-paper-grid')).toHaveClass('mp-paper-stacked')
  })

  it('titles the block «Operaciones cerradas» when no open trade is listed', () => {
    const closed = (t) => entry({ ...t, round_trips: t.round_trips.filter((r) => r.status === 'closed') })
    show(running, { tradesA: closed(running.trades.A), tradesB: closed(running.trades.B) })
    expect(screen.getByRole('heading', { level: 2, name: 'Operaciones cerradas' })).toBeInTheDocument()
    expect(screen.getByTestId('paper-trades-A')).toHaveTextContent('12 operaciones')
  })

  it('has round percent ticks and a keyboard and hover readout on the curve', () => {
    show(running)
    const curve = screen.getByTestId('paper-curve-A')
    const ticks = [...curve.querySelectorAll('[data-testid="paper-tick"]')].map((t) => t.textContent)
    expect(ticks.length).toBeGreaterThanOrEqual(3)
    expect(ticks.length).toBeLessThanOrEqual(4)
    for (const t of ticks) expect(t).toMatch(/^[+-]?\d+(,\d+)? %$/)
    const readout = () => within(curve).getByTestId('paper-readout').textContent
    expect(readout()).toContain('26/12 12:00 UTC')
    expect(readout()).toMatch(/Cuenta paper \+0,85 %/)
    expect(readout()).toMatch(/Modelo \+0,58 %/)
    const chart = card('curve', 'A').getByRole('img')
    fireEvent.keyDown(chart, { key: 'Home' })
    expect(readout()).toContain('02/12 00:00 UTC')
    fireEvent.keyDown(chart, { key: 'ArrowRight' })
    expect(readout()).toContain('02/12 12:00 UTC')
    fireEvent.keyDown(chart, { key: 'End' })
    chart.getBoundingClientRect = () => ({ left: 0, width: 600 })
    fireEvent.mouseMove(chart, { clientX: 0 })
    expect(readout()).toContain('02/12 00:00 UTC')
    fireEvent.mouseLeave(chart)
    expect(readout()).toContain('26/12 12:00 UTC')
  })

  it('shows why the trades are not available', () => {
    show(running, { tradesA: entry({ ...running.trades.A, round_trips: null, round_trips_reason: 'records_do_not_match_position' }) })
    const a = screen.getByTestId('paper-trades-A')
    expect(a).toHaveTextContent('Los registros no coinciden con la posición')
    expect(a).not.toHaveTextContent('/ 0 trades')
    expect(a.querySelector('table')).toBeNull()
    cleanup()
    const { round_trips, ...old } = running.trades.A
    show(running, { tradesA: entry(old) })
    expect(screen.getByTestId('paper-trades-A')).toHaveTextContent('no informa las operaciones')
  })

  it('states once when the comparison starts', () => {
    show(running)
    expect(screen.getAllByText(/La comparación empieza cuando el bot pudo actuar/)).toHaveLength(1)
  })

  it('draws the curve comparison only when both exist', () => {
    show(running)
    expect(card('curve', 'A').getByRole('img')).toBeInTheDocument()
    cleanup()
    show(running, { equityA: { data: null, error: 'HTTP 404', status: 404, stale: true, loaded: true } })
    expect(screen.getByTestId('paper-curve-A')).toHaveTextContent('HTTP 404')
    expect(card('curve', 'A').queryByRole('img')).toBeNull()
    expect(card('curve', 'B').getByRole('img')).toBeInTheDocument()
  })

  it('keeps the other blocks when one endpoint fails', () => {
    const fail = { data: null, error: 'Error de red', stale: true, loaded: true }
    show(running, { tradesA: fail })
    expect(screen.getByTestId('paper-trades-A')).toHaveTextContent('Error de red')
    expect(screen.getByTestId('paper-money-A')).toHaveTextContent('10.085,40 USDT')
    expect(card('trades', 'B').getByText('5 operaciones, 1 abierta')).toBeInTheDocument()
    cleanup()
    show(running, { status: fail })
    expect(screen.getByTestId('paper-status-error')).toHaveTextContent('Error de red')
    expect(screen.queryByTestId('paper-empty')).toBeNull()
    expect(card('trades', 'B').getByText('5 operaciones, 1 abierta')).toBeInTheDocument()
    expect(screen.getByTestId('paper-money-A')).toHaveTextContent('—')
  })
})

describe('usePaperData', () => {
  const setVisible = (v) => Object.defineProperty(document, 'visibilityState', { configurable: true, value: v })
  const stub = () => {
    const fetchMock = vi.fn(async (url) => (String(url).includes('paper-status')
      ? { ok: true, status: 200, json: async () => running.status }
      : { ok: false, status: 404, json: async () => ({ detail: 'Not Found' }) }))
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }

  it('polls every 30 s only while visible and keeps failures apart', async () => {
    vi.useFakeTimers()
    setVisible('visible')
    const fetchMock = stub()
    const { result } = renderHook(() => usePaperData(true))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(fetchMock.mock.calls.map((c) => c[0].split('/api/hourly-flow/')[1]).sort()).toEqual([
      'paper-equity?account=A', 'paper-equity?account=B', 'paper-status', 'paper-trades?account=A', 'paper-trades?account=B',
    ])
    expect(result.current.status.data.bot_id).toBe('btc_multi_signal_v1')
    expect(result.current.tradesA.error).toBe('Not Found')
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    expect(fetchMock).toHaveBeenCalledTimes(10)
    setVisible('hidden')
    await act(async () => { await vi.advanceTimersByTimeAsync(90_000) })
    expect(fetchMock).toHaveBeenCalledTimes(10)
    setVisible('visible')
  })

  it('asks only for the state outside the Paper tab', async () => {
    setVisible('visible')
    const fetchMock = stub()
    renderHook(() => usePaperData(false))
    await act(async () => {})
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})

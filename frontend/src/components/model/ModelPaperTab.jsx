import { formatNumber } from '../../utils/format'
import MetricsGrid from '../nautilus/MetricsGrid'
import TradesDetailTable from '../nautilus/TradesDetailTable'
import PaperEquityChart from './PaperEquityChart'
import { computeLiveMetrics, formatUtcDateTime, isNum, parseUtcMs } from './modelFormat'
import {
  accountLabel, accountState, btc, buildComparison, dash, dataSafetyNotes, lastSkip, limitRows, limitTone, modelFlagNotes,
  neverStarted, PAPER_ACCOUNTS, pct, price, reasonText, s10Checks, sentence, signedPct, signedUsdt, START_COMMAND,
  usdt, when,
} from './paperFormat'

const TONES = { pass: 'mp-positive', fail: 'mp-negative', ok: 'mp-positive', bad: 'mp-negative' }
const VERDICTS = { pass: 'Cumple', fail: 'No cumple', unknown: 'Todavía no se puede medir', info: 'Referencia' }
const PUBLICATION_DELAY_MS = 12 * 60_000
const FLOOR_NOTE = 'Cuando el modelo pide poco, esta cuenta compra el mínimo que permite Binance.'
const SKIP_TEXT = {
  min_notional: 'la orden no llega a 50 USDT',
  rounds_to_zero: 'el tamaño redondea a cero (menos de 0,001 BTC)',
}

const sign = (v) => (isNum(v) && v !== 0 ? (v > 0 ? 'mp-positive' : 'mp-negative') : '')

function endpointError(entry) {
  if (!entry?.error) return null
  const kept = entry.data ? ' Se muestran los últimos datos leídos.' : ''
  return `No se pudo leer el servicio: ${entry.error}.${kept}`
}

function Kv({ label, children, tone = '' }) {
  return (
    <div className="mp-kv">
      <span>{label}</span>
      <b className={tone}>{children}</b>
    </div>
  )
}

function Section({ title, slug, accounts, note, stacked = false, children }) {
  return (
    <section className="mp-card mp-paper-section">
      <div className="mp-card-head">
        <h2>{title}</h2>
        {note && <span className="mp-note">{note}</span>}
      </div>
      <div className={`mp-paper-grid${stacked ? ' mp-paper-stacked' : ''}`}>
        {accounts.map((a) => (
          <article
            key={a.id}
            className="mp-subcard"
            data-testid={`paper-${slug}-${a.id}`}
            style={a.data?.stale || a.statusStale ? { opacity: 0.65 } : undefined}
          >
            <div className="mp-card-head">
              <h3>{a.label}</h3>
              <span className="mp-chip mp-chip-sim">Simulado</span>
            </div>
            {children(a)}
          </article>
        ))}
      </div>
    </section>
  )
}

function StateCard({ id, data }) {
  if (!data) return <p className="mp-note">— sin lectura del estado.</p>
  const s = accountState(data, id)
  return (
    <>
      <p className={`mp-paper-state ${TONES[s.tone] || ''}`}>{s.label}</p>
      <p className="mp-summary">{s.reason}</p>
      <p className="mp-note">{s.action}</p>
      {dataSafetyNotes(data).map((note) => <p key={note} className="mp-alert-inline">{note}</p>)}
      <Kv label="Última señal de vida">{when(data.last_heartbeat_ts)}</Kv>
      {data.minimum_order_floor && <p className="mp-note">{FLOOR_NOTE}</p>}
    </>
  )
}

function LimitBar({ row }) {
  const text = row.left === null ? '—' : row.reached ? 'alcanzado' : `faltan ${formatNumber(row.left, 2)} puntos`
  return (
    <div className="mp-paper-limit">
      <span>{row.label} {row.limit === null ? '—' : `${formatNumber(row.limit, 0)} %`}</span>
      <span className="mp-paper-track" aria-hidden="true">
        {row.used !== null && (
          <i style={{ width: `${row.used * 100}%`, background: `var(--color-${limitTone(row.used)})` }} />
        )}
      </span>
      <b>{text}</b>
    </div>
  )
}

function MoneyCard({ data }) {
  const a = data || {}
  const total = isNum(a.equity) && isNum(a.initial_capital) ? a.equity - a.initial_capital : null
  return (
    <>
      <Kv label="Equity">{usdt(a.equity)}</Kv>
      <Kv label="Resultado total" tone={sign(total)}>{signedUsdt(total)} · {signedPct(a.result_pct)}</Kv>
      <Kv label="Resultado de hoy (UTC)" tone={sign(a.day_result_usdt)}>
        {signedUsdt(a.day_result_usdt)} · {signedPct(a.day_result_pct)}
      </Kv>
      <Kv label="Máximo alcanzado">{usdt(a.peak_equity)}</Kv>
      <Kv label="Caída desde el máximo">{pct(a.drawdown_pct)}</Kv>
      <Kv label="Pérdida del día">{pct(a.day_loss_pct)}</Kv>
      <div className="mp-divider" />
      {limitRows(a).map((row) => <LimitBar key={row.id} row={row} />)}
    </>
  )
}

function decisionText(data, nextDecisionTs) {
  if (['paused', 'ended', 'stopped', 'not_available'].includes(data.status)) return 'no va a actuar en este estado'
  const ms = parseUtcMs(nextDecisionTs)
  if (ms === null || ms + 3_600_000 < (data.last_heartbeat_ts ?? 0)) return '—'
  return `${formatUtcDateTime(ms)} (se publica cerca de ${formatUtcDateTime(ms + PUBLICATION_DELAY_MS).slice(6)})`
}

function floorUse(data) {
  const count = data.counters?.minimum_floor_used
  if (!isNum(count)) return '—'
  if (count === 0) return 'todavía no'
  const last = data.minimum_floor
  const times = `${formatNumber(count, 0)} ${count === 1 ? 'vez' : 'veces'}`
  return last ? `${times} · la última ${when(last.ts_ms)} (${btc(last.quantity)})` : times
}

function PositionCard({ data, orderLog, nextDecisionTs }) {
  if (!data) return <p className="mp-note">— sin lectura de la posición.</p>
  const qty = data.position_qty
  const flat = isNum(qty) && Math.abs(qty) < 1e-9
  const held = isNum(qty) && !flat
  const openResult = held && data.avg_entry_price > 0 && data.last_price > 0
    ? qty * (data.last_price - data.avg_entry_price) : null
  const decided = data.counters?.decisions_matched > 0
  const orders = Array.isArray(data.open_orders) ? data.open_orders : []
  const skipped = lastSkip(orderLog, data)
  const side = !isNum(qty) ? '—' : flat ? 'Sin posición' : qty > 0 ? 'Largo' : 'Corto'
  return (
    <>
      <Kv label="Posición">{side}{held ? ` ${btc(Math.abs(qty))}` : ''}</Kv>
      <Kv label="Precio de entrada">{held ? price(data.avg_entry_price) : '—'}</Kv>
      <Kv label="Resultado abierto" tone={sign(openResult)}>{signedUsdt(openResult)}</Kv>
      <Kv label="Exposición que pide el modelo">
        {decided ? dash(data.target_exposure, (v) => signedPct(v * 100)) : 'todavía no hubo decisión'}
      </Kv>
      <Kv label="Posición objetivo / real">{decided ? btc(data.expected_position_qty) : '—'} / {btc(qty)}</Kv>
      {data.engine?.mismatch && (
        <p className="mp-alert-inline">
          No coinciden. Registros: {btc(qty)}. Motor: {btc(data.engine.position_qty)}.
        </p>
      )}
      <div className="mp-divider" />
      {orders.length === 0 && <p className="mp-note">{isNum(qty) ? 'No hay órdenes esperando.' : '— sin datos de órdenes.'}</p>}
      {orders.map((o) => (
        <p key={o.client_order_id} className="mp-summary">
          {o.side === 'BUY' ? 'Compra' : 'Venta'} {btc(o.remaining_qty)} a{' '}
          {o.order_type === 'MARKET' ? `mercado (${reasonText(o.reason)})` : price(o.price)} · desde {when(o.posted_ts_ms)}
        </p>
      ))}
      {skipped && (
        <p className="mp-alert-inline">
          El último cambio se saltó: el modelo pide {signedPct(skipped.target * 100)} y {SKIP_TEXT[skipped.reason]}.
          {' '}Saltadas por este motivo: {dash(skipped.count, (n) => formatNumber(n, 0))}.
        </p>
      )}
      {data.minimum_order_floor && <Kv label="Usó el mínimo de Binance">{floorUse(data)}</Kv>}
      <Kv label="Próxima decisión">{decisionText(data, nextDecisionTs)}</Kv>
    </>
  )
}

function CurveCard({ data, equity }) {
  const error = endpointError(equity)
  if (!equity?.data) return <p className="mp-note">{error || 'Cargando la curva…'}</p>
  const comparison = buildComparison(equity.data, data?.initial_capital)
  return (
    <>
      {error && <p className="mp-alert-inline">{error}</p>}
      {comparison.reason
        ? <p className="mp-note">{comparison.reason}</p>
        : <PaperEquityChart comparison={comparison} />}
      {modelFlagNotes(equity.data.model_flags).map((note) => <p key={note} className="mp-note">{note}</p>)}
    </>
  )
}

const STAT_TILES = [
  { key: 'count', label: 'Operaciones', help: 'Operaciones cerradas.', kind: 'structural', decimals: 0 },
  { key: 'profitFactor', label: 'Profit factor', help: 'Ganancia bruta dividida por la pérdida bruta.', kind: 'structural' },
  { key: 'winRate', label: 'Aciertos', help: 'Operaciones ganadoras sobre el total.', kind: 'structural', suffix: ' %', decimals: 1 },
  { key: 'avgWin', label: 'Ganancia media', help: 'En % del capital inicial.', kind: 'structural', suffix: ' %' },
  { key: 'avgLoss', label: 'Pérdida media', help: 'En % del capital inicial.', kind: 'structural', suffix: ' %' },
  { key: 'maxDrawdown', label: 'Peor caída', help: 'Sobre las operaciones cerradas, en puntos de % del capital.', kind: 'structural', suffix: ' %' },
  { key: 'stagnationDays', label: 'Estancamiento (días)', help: 'Mayor racha sin superar el máximo.', kind: 'structural', decimals: 1 },
  { key: 'fees', label: 'Comisiones', help: 'Todas las comisiones pagadas por la cuenta.', kind: 'structural', suffix: ' USDT' },
  { key: 'funding', label: 'Funding pagado', help: 'Neto; negativo es cobrado.', kind: 'structural', suffix: ' USDT' },
]
const SAMPLE_KEYS = ['profitFactor', 'winRate', 'avgWin', 'avgLoss']

// The net result goes right after the dates so it is never cut off.
const COLUMNS = [
  { key: 'side', label: 'Lado', width: 48, align: 'center' },
  { key: 'status', label: 'Estado', width: 60 },
  { key: 'opened_at', label: 'Entrada', sortable: true, width: 112 },
  { key: 'closed_at', label: 'Salida', sortable: true, width: 112 },
  { key: 'net_usdt', label: 'Neto USDT', sortable: true, width: 76, align: 'right' },
  { key: 'net_pct_initial', label: '% capital', sortable: true, width: 68, align: 'right' },
  { key: 'entry_avg', label: 'Precio entrada', width: 86, align: 'right' },
  { key: 'exit_avg', label: 'Precio salida', width: 86, align: 'right' },
  { key: 'max_size_btc', label: 'BTC máx.', width: 60, align: 'right' },
  { key: 'max_exposure_pct', label: 'Expo. máx.', width: 70, align: 'right' },
  { key: 'additions', label: 'Ampl.', width: 44, align: 'right' },
  { key: 'gross_usdt', label: 'Bruto', width: 68, align: 'right' },
  { key: 'fees_usdt', label: 'Comisión', width: 64, align: 'right' },
  { key: 'funding_usdt', label: 'Funding', width: 60, align: 'right' },
]

function tradeCell(col, t) {
  const value = t[col.key]
  switch (col.key) {
    case 'side': return value === 'long' ? 'Largo' : 'Corto'
    case 'status': return value === 'open' ? <b style={{ color: 'var(--color-warning)' }}>Abierta</b> : 'Cerrada'
    case 'opened_at':
    case 'closed_at': return when(value)
    case 'entry_avg':
    case 'exit_avg': return price(value)
    case 'max_size_btc': return dash(value, (n) => formatNumber(n, 3))
    case 'max_exposure_pct': return pct(value)
    case 'gross_usdt':
    case 'fees_usdt':
    case 'funding_usdt': return dash(value, (n) => formatNumber(n, 2))
    case 'net_usdt': return <span className={sign(value)}>{dash(value, (n) => formatNumber(n, 2))}</span>
    case 'net_pct_initial': return <span className={sign(value)}>{signedPct(value)}</span>
    default: return value
  }
}

function tradeCount(total, open) {
  const text = `${formatNumber(total, 0)} ${total === 1 ? 'operación' : 'operaciones'}`
  return open ? `${text}, ${formatNumber(open, 0)} ${open === 1 ? 'abierta' : 'abiertas'}` : text
}

function TradesCard({ data, trades }) {
  const error = endpointError(trades)
  const body = trades?.data
  if (!body) return <p className="mp-note">{error || 'Cargando operaciones…'}</p>
  const rows = Array.isArray(body.round_trips) ? body.round_trips : null
  const closed = rows?.filter((t) => t.status === 'closed') || []
  const m = computeLiveMetrics(closed.map((t) => ({
    result_percent_of_capital: t.net_pct_initial, close_ts: t.closed_at, entry_ts: t.opened_at,
  })))
  const metrics = {
    count: rows ? closed.length : null,
    profitFactor: m.profitFactor,
    winRate: m.winRate,
    avgWin: m.avgWin,
    avgLoss: m.avgLoss,
    maxDrawdown: m.maxDrawdownPct,
    stagnationDays: m.stagnation.days,
    fees: data?.counters?.fees_usdt,
    funding: data?.counters?.funding_usdt,
  }
  const tiles = STAT_TILES.map((tile) => (rows && SAMPLE_KEYS.includes(tile.key) && closed.length < 10
    ? { ...tile, text: () => 'muestra insuficiente' } : tile))
  return (
    <>
      {error && <p className="mp-alert-inline">{error}</p>}
      <MetricsGrid metrics={metrics} degraded={false} tiles={tiles} columns={3} />
      {!rows ? (
        <p className="mp-note">
          {body.round_trips_reason
            ? `Operaciones no disponibles. ${sentence(body.round_trips_reason)}`
            : 'El servicio todavía no informa las operaciones.'}
        </p>
      ) : (
        <>
          <p className="mp-note" style={{ marginTop: 8 }}>{tradeCount(rows.length, rows.length - closed.length)}</p>
          <div className="mp-table-scroll">
            <TradesDetailTable
              trades={rows}
              columns={COLUMNS}
              renderCell={tradeCell}
              showReasonFilter={false}
              showToolbar={false}
              showFooter={false}
              virtualized={false}
              spreadWidth
              emptyMessage="Todavía no hay operaciones"
            />
          </div>
          <p className="mp-tiny">
            El neto descuenta comisiones y funding (positivo es pagado). La abierta está valuada al último precio; las
            estadísticas cuentan solo las cerradas.
          </p>
        </>
      )}
    </>
  )
}

function ChecksCard({ id, data }) {
  const c = data?.counters || {}
  const count = (v) => dash(v, (n) => formatNumber(n, 0))
  return (
    <>
      {s10Checks(data, id).map((check) => (
        <div key={check.id} className="mp-paper-check">
          <span>{check.label}</span>
          <b className={TONES[check.state] || ''}>{VERDICTS[check.state]}</b>
          <span className="mp-note">{check.detail}</span>
        </div>
      ))}
      <div className="mp-divider" />
      <Kv label="Cierres inmediatos">{count(c.taker_closes)}</Kv>
      <Kv label="Saltadas por el mínimo">{count(c.changes_skipped_minimum)}</Kv>
      <Kv label="Decisiones perdidas">{count(c.decisions_missed)}</Kv>
      <Kv label="Llegaron tarde pero se usaron">{count(c.decisions_late)}</Kv>
      <Kv label="Publicadas tarde por el modelo (no cuentan contra el bot)">{count(data?.s10?.decisions_source_late)}</Kv>
      <Kv label="Re-publicadas">{count(c.orders_reposted)}</Kv>
    </>
  )
}

export default function ModelPaperTab({ paper, nextDecisionTs }) {
  const { status } = paper
  const error = endpointError(status)
  const empty = !status.stale && neverStarted(status.data)
  const accounts = PAPER_ACCOUNTS.map((a) => ({
    ...a,
    label: accountLabel(a.id, status.data?.accounts?.[a.id]),
    data: status.data?.accounts?.[a.id] || null,
    statusStale: status.stale && Boolean(status.data),
  }))

  const hasOpen = PAPER_ACCOUNTS.some((a) => paper[`trades${a.id}`]?.data?.round_trips?.some((t) => t.status === 'open'))
  const tradesTitle = hasOpen ? 'Operaciones' : 'Operaciones cerradas'

  return (
    <div className="mp-tab">
      <div className="mp-page-head">
        <div>
          <h1>MAREA en paper</h1>
          <p>Dos cuentas con dinero ficticio. Esta página solo lee: no enciende, no apaga y no opera. Horas en UTC.</p>
        </div>
      </div>
      {error && <div className="mp-state-banner" data-testid="paper-status-error">{error}</div>}
      {!status.loaded && <p className="mp-note">Cargando el estado…</p>}
      {empty ? (
        <section className="mp-card" data-testid="paper-empty">
          <h2 className="mp-live-empty">MAREA todavía no se encendió</h2>
          <p className="mp-note">
            Se enciende con su propio script, <code>{START_COMMAND}</code>. Cuando corra, acá se ven las dos cuentas
            simuladas.
          </p>
        </section>
      ) : (
        <div className="mp-stack">
          <Section title="Estado" slug="state" accounts={accounts}>
            {(a) => <StateCard id={a.id} data={a.data} />}
          </Section>
          <Section title="Dinero" slug="money" accounts={accounts}>
            {(a) => <MoneyCard data={a.data} />}
          </Section>
          <Section title="¿Opera como debe?" slug="checks" accounts={accounts} note="Hay veredicto desde 25 decisiones, 10 órdenes completadas y 48 horas con posición; el objetivo se mira al mes.">
            {(a) => <ChecksCard id={a.id} data={a.data} />}
          </Section>
          <Section title="Posición y órdenes" slug="position" accounts={accounts}>
            {(a) => (
              <PositionCard data={a.data} orderLog={paper[`trades${a.id}`]?.data?.orders} nextDecisionTs={nextDecisionTs} />
            )}
          </Section>
          <Section
            title="Curva de equity"
            slug="curve"
            accounts={accounts}
            note="En % del capital inicial. La comparación empieza cuando el bot pudo actuar: el tiempo apagado se cuenta aparte, en las decisiones perdidas."
          >
            {(a) => <CurveCard data={a.data} equity={paper[`equity${a.id}`]} />}
          </Section>
          <Section title={tradesTitle} slug="trades" accounts={accounts} stacked>
            {(a) => <TradesCard data={a.data} trades={paper[`trades${a.id}`]} />}
          </Section>
        </div>
      )}
    </div>
  )
}

import { useMemo, useState } from 'react'
import { formatNumber, formatSigned } from '../../utils/format'
import EquityCurveChart from '../nautilus/EquityCurveChart'
import MetricsGrid from '../nautilus/MetricsGrid'
import TradesDetailTable from '../nautilus/TradesDetailTable'
import {
  computeLiveMetrics,
  filterTradesBySide,
  formatExposurePct,
  formatPlainPct,
  formatPriceValue,
  formatScoreValue,
  formatSignedPct,
  formatSide,
  formatUtcDate,
  formatUtcDateTime,
  isNum,
  parseUtcMs,
  reasonLabel,
} from './modelFormat'
import { StatusBadge } from './ModelParts'

const METRIC_LABELS = {
  dias: 'Días',
  total: 'Total',
  anual: 'Anual',
  compuesto_total: 'Compuesto total',
  sharpe: 'Sharpe',
  sortino: 'Sortino',
  dd: 'Peor caída',
  ret_dd_anual: 'Anual / caída',
  ret_total_dd: 'Total / caída',
  estanc_dias: 'Estancamiento (días)',
  estanc_fin: 'Fin del estancamiento',
  estanc_abierto: 'Estancamiento abierto',
  trades: 'Operaciones',
  por_mes: 'Operaciones / mes',
  largos: 'Largos',
  cortos: 'Cortos',
  wr: 'Aciertos',
  pf: 'Profit factor',
  gan_media: 'Ganancia media',
  perd_media: 'Pérdida media',
  mejor: 'Mejor operación',
  peor: 'Peor operación',
  dur_med_h: 'Duración mediana (h)',
  dur_media_h: 'Duración media (h)',
  racha_perd: 'Racha de pérdidas',
  meses_pos: 'Meses positivos',
  meses: 'Meses',
  mejor_mes: 'Mejor mes',
  peor_mes: 'Peor mes',
  expo_media: 'Exposición media',
  tiempo_en_mercado: 'Tiempo en mercado',
  ajustes: 'Ajustes',
  pf_largos: 'PF largos',
  pf_cortos: 'PF cortos',
  trades_por_regla: 'Trades por regla',
  anual_compuesto: 'Anual compuesto',
  sharpe_diario: 'Sharpe diario',
  dd_diario: 'Peor caída diaria',
  estanc_inicio: 'Inicio del estancamiento',
  ordenes_nautilus: 'Órdenes Nautilus',
}

const SIGNED_PCT_KEYS = new Set(['total', 'anual', 'anual_compuesto', 'compuesto_total', 'ret_dd_anual', 'ret_total_dd', 'gan_media', 'perd_media', 'mejor', 'peor', 'mejor_mes', 'peor_mes'])
const PLAIN_PCT_KEYS = new Set(['dd', 'dd_diario', 'wr', 'expo_media', 'tiempo_en_mercado'])

function formatMetric(key, value) {
  if (value === null || value === undefined) return '—'
  if (key === 'estanc_abierto') return value ? 'sí' : 'no'
  if (key === 'estanc_fin' || key === 'estanc_inicio') {
    if (typeof value !== 'string') return '—'
    return `${value.slice(8, 10)}/${value.slice(5, 7)}/${value.slice(0, 4)}`
  }
  if (key === 'trades_por_regla') {
    return Array.isArray(value) ? `${formatNumber(value.length, 0)} reglas` : '—'
  }
  if (!isNum(value)) return String(value)
  if (SIGNED_PCT_KEYS.has(key)) return formatSignedPct(value, 2)
  if (PLAIN_PCT_KEYS.has(key)) return formatPlainPct(value, 2)
  if (key === 'pf' || key === 'sharpe' || key === 'sharpe_diario' || key === 'sortino' || key === 'por_mes' || key === 'ret_dd_anual'
      || key === 'ret_total_dd' || key === 'pf_largos' || key === 'pf_cortos' || key === 'dur_media_h') {
    return formatNumber(value, 2)
  }
  return formatNumber(value, Number.isInteger(value) ? 0 : 2)
}

function periodBy(periods, id) {
  return periods.find((p) => p.id === id) || null
}

function stagnationText(metrics) {
  if (!metrics || !isNum(metrics.estanc_dias)) return '—'
  const days = `${formatNumber(metrics.estanc_dias, 0)} días`
  if (metrics.estanc_fin) return `${days} hasta ${formatMetric('estanc_fin', metrics.estanc_fin)}`
  return metrics.estanc_abierto ? `${days} · abierto` : days
}

function concentrationFromTrades(trades) {
  const values = (trades || []).map((t) => t?.pnl_pct).filter((v) => isNum(v))
  if (values.length === 0) return null
  const sorted = values.slice().sort((a, b) => b - a)
  const top4 = sorted.slice(0, 4)
  const top4Sum = top4.reduce((a, b) => a + b, 0)
  const positiveSum = values.filter((v) => v > 0).reduce((a, b) => a + b, 0)
  const total = values.reduce((a, b) => a + b, 0)
  return {
    count: values.length,
    top4Sum,
    share: positiveSum > 0 ? (top4Sum / positiveSum) * 100 : null,
    withoutTop4: total - top4Sum,
  }
}

function BacktestingTradeCell(col, trade) {
  switch (col.key) {
    case 'id':
      return <span style={{ color: 'var(--color-text-muted)' }}>{trade.id ?? '—'}</span>
    case 'open':
      return <span className="mp-mono">{formatUtcDateTime(trade.open, { withYear: true })}</span>
    case 'close':
      return <span className="mp-mono">{formatUtcDateTime(trade.close, { withYear: true })}</span>
    case 'side':
      return (
        <span style={{ color: trade.side === 'Largo' ? 'var(--color-positive)' : trade.side === 'Corto' ? 'var(--color-negative)' : 'var(--color-neutral)', fontWeight: 650 }}>
          {trade.side || '—'}
        </span>
      )
    case 'hours':
      return <span>{isNum(trade.hours) ? formatNumber(trade.hours, 0) : '—'}</span>
    case 'entry':
      return <span>{formatPriceValue(trade.entry)}</span>
    case 'exit':
      return <span>{formatPriceValue(trade.exit)}</span>
    case 'max_exposure':
      return <span>{isNum(trade.max_exposure) ? `${formatNumber(trade.max_exposure, 1)} %` : '—'}</span>
    case 'pnl_pct': {
      const color = trade.pnl_pct > 0 ? 'var(--color-positive)' : trade.pnl_pct < 0 ? 'var(--color-negative)' : 'var(--color-neutral)'
      return <span style={{ color, fontVariantNumeric: 'tabular-nums' }}>{formatSignedPct(trade.pnl_pct, 2)}</span>
    }
    default:
      return '—'
  }
}

const MODEL_TRADE_COLUMNS = [
  { key: 'id', label: '#', width: 40, align: 'center', sortable: false },
  { key: 'open', label: 'Apertura (UTC)', width: 132, align: 'left', sortable: true },
  { key: 'close', label: 'Cierre (UTC)', width: 132, align: 'left', sortable: true },
  { key: 'side', label: 'Lado', width: 64, align: 'left', sortable: false },
  { key: 'hours', label: 'Horas', width: 58, align: 'right', sortable: true },
  { key: 'entry', label: 'Entrada', width: 88, align: 'right', sortable: false },
  { key: 'exit', label: 'Salida', width: 88, align: 'right', sortable: false },
  { key: 'max_exposure', label: 'Exposición máx.', width: 112, align: 'right', sortable: false },
  { key: 'pnl_pct', label: 'Resultado', width: 88, align: 'right', sortable: true },
]

function LiveTradeCell(col, trade) {
  if (col.key === 'result') {
    if (!isNum(trade.result_percent_of_capital)) {
      return <span title={reasonLabel(trade.reason)}>{reasonLabel(trade.reason || 'sin resultado')}</span>
    }
    const color = trade.result_percent_of_capital > 0 ? 'var(--color-positive)' : trade.result_percent_of_capital < 0 ? 'var(--color-negative)' : 'var(--color-neutral)'
    return (
      <span style={{ color, fontVariantNumeric: 'tabular-nums' }} title={trade.funding_complete === false ? 'Funding incompleto' : undefined}>
        {formatSignedPct(trade.result_percent_of_capital, 2)}
        {(trade.pending_execution_price || trade.entry_provisional || trade.funding_complete === false) ? ' · parcial' : ''}
      </span>
    )
  }
  switch (col.key) {
    case 'id': return <span style={{ color: 'var(--color-text-muted)' }}>{trade.id ?? '—'}</span>
    case 'open': return <span className="mp-mono">{formatUtcDateTime(trade.entry_ts, { withYear: true })}</span>
    case 'close': return <span className="mp-mono">{formatUtcDateTime(trade.close_ts, { withYear: true })}</span>
    case 'side': return (
      <span style={{ color: trade.side === 'long' ? 'var(--color-positive)' : trade.side === 'short' ? 'var(--color-negative)' : 'var(--color-neutral)', fontWeight: 650 }}>
        {formatSide(trade.side)}
      </span>
    )
    case 'hours': {
      const start = parseUtcMs(trade.entry_ts)
      const end = parseUtcMs(trade.close_ts)
      const hours = start !== null && end !== null ? (end - start) / 3_600_000 : null
      return <span>{hours === null ? '—' : formatNumber(hours, 0)}</span>
    }
    case 'entry': return <span>{formatPriceValue(trade.average_entry ?? trade.entry_price)}</span>
    case 'exit': return <span>{formatPriceValue(trade.close_price)}</span>
    case 'exposure': return <span>{formatExposurePct(trade.exposure)}</span>
    default: return '—'
  }
}

const LIVE_TRADE_COLUMNS = [
  { key: 'id', label: '#', width: 40, align: 'center', sortable: false },
  { key: 'open', label: 'Apertura (UTC)', width: 132, align: 'left', sortable: true },
  { key: 'close', label: 'Cierre (UTC)', width: 132, align: 'left', sortable: true },
  { key: 'side', label: 'Lado', width: 64, align: 'left', sortable: false },
  { key: 'hours', label: 'Horas', width: 58, align: 'right', sortable: false },
  { key: 'entry', label: 'Entrada', width: 88, align: 'right', sortable: false },
  { key: 'exit', label: 'Salida', width: 88, align: 'right', sortable: false },
  { key: 'exposure', label: 'Exposición', width: 104, align: 'right', sortable: false },
  { key: 'result', label: 'Resultado', width: 128, align: 'right', sortable: true },
]

function FilterButtons({ value, onChange, testId, labels }) {
  return (
    <div className="mp-filters" role="group" aria-label="Filtrar operaciones por lado" data-testid={testId}>
      {[
        ['all', labels?.all || 'Todas'],
        ['long', labels?.long || 'Largos'],
        ['short', labels?.short || 'Cortos'],
      ].map(([key, label]) => (
        <button
          key={key}
          type="button"
          className="mp-fbtn"
          aria-pressed={value === key ? 'true' : 'false'}
          onClick={() => onChange(key)}
        >
          {label}
        </button>
      ))}
    </div>
  )
}

function FullReplayBlock({ fullReplay }) {
  const data = fullReplay?.data && typeof fullReplay.data === 'object' ? fullReplay.data : {}
  const versions = data.versions && typeof data.versions === 'object' ? data.versions : {}
  const versionRows = ['P1', 'P2'].map((key) => {
    const version = versions[key]
    if (!version || typeof version !== 'object') return null
    const total = version.total && typeof version.total === 'object' ? version.total : {}
    const trades = total.trades && typeof total.trades === 'object' ? total.trades : {}
    const window = version.window && typeof version.window === 'object' ? version.window : {}
    return {
      key,
      window: window.start || window.end_exclusive ? `${window.start || '—'} → ${window.end_exclusive || '—'}` : '—',
      model: version.model || '—',
      trades: formatNumber(trades.trades, 0),
      total: formatSignedPct(total.total_return_simple_pct, 2),
      annual: formatSignedPct(total.annual_return_simple_pct, 2),
      sharpe: formatNumber(total.sharpe, 2),
      dd: formatPlainPct(total.max_drawdown_pct, 2),
      stagnation: isNum(total.stagnation_days)
        ? `${formatNumber(total.stagnation_days, 0)} días hasta ${formatMetric('estanc_fin', total.stagnation_end)}`
        : '—',
    }
  }).filter(Boolean)
  const scalarMeta = [
    ['Esquema', data.schema],
    ['Sólo investigación', data.research_only === true ? 'sí' : data.research_only === false ? 'no' : null],
    ['Generado (stats)', data.generated_utc || data.generated_at],
  ].filter(([, value]) => value !== null && value !== undefined && value !== '')
  return (
    <div className="mp-subcard" style={{ marginTop: 12 }} data-testid="full-replay-block">
      <div className="mp-card-head">
        <h3>Replay Nautilus completo (stats.json)</h3>
        <div className="mp-card-chips">
          <span className="mp-chip">{fullReplay.source || '—'}</span>
          <span className="mp-chip">{formatUtcDateTime(fullReplay.generated_at, { withYear: true })}</span>
        </div>
      </div>
      {data.promotion_warning && (
        <p className="mp-note" style={{ marginBottom: 8 }}>
          <b>Advertencia:</b> {data.promotion_warning}
        </p>
      )}
      {versionRows.length > 0 ? (
        <div className="mp-table-scroll" role="region" aria-label="Resumen del replay Nautilus" tabIndex={0}>
          <table className="mp-metrics-table">
            <thead>
              <tr>
                <th scope="col">Periodo</th>
                <th scope="col">Ventana</th>
                <th scope="col">Modelo</th>
                <th scope="col">Operaciones</th>
                <th scope="col">Total</th>
                <th scope="col">Anual</th>
                <th scope="col">Sharpe</th>
                <th scope="col">Peor caída</th>
                <th scope="col">Estancamiento</th>
              </tr>
            </thead>
            <tbody>
              {versionRows.map((row) => (
                <tr key={row.key}>
                  <td>{row.key === 'P1' ? 'P1 · 2021–23 sin DOM' : 'P2 · 2024–26 con DOM'}</td>
                  <td>{row.window}</td>
                  <td>{row.model}</td>
                  <td>{row.trades}</td>
                  <td>{row.total}</td>
                  <td>{row.annual}</td>
                  <td>{row.sharpe}</td>
                  <td>{row.dd}</td>
                  <td>{row.stagnation}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="mp-note">El archivo de stats no trae versiones P1/P2; se muestra solo su metadato.</p>
      )}
      {scalarMeta.length > 0 && (
        <p className="mp-note" style={{ marginTop: 7 }}>
          {scalarMeta.map(([k, v]) => `${k}: ${v}`).join(' · ')}
        </p>
      )}
      <p className="mp-note" style={{ marginTop: 7 }}>
        P1 y P2 son versiones distintas del modelo y nunca se unen en una sola curva.
        Evidencia de replay de investigación; no aprueba paper ni dinero real.
      </p>
    </div>
  )
}

function BacktestingBlock({ entry }) {
  const data = entry?.data
  const backtesting = data?.backtesting
  const loading = !entry?.loaded && !data
  const [sideFilter, setSideFilter] = useState('all')
  const trades = backtesting?.trades || []
  const filteredTrades = useMemo(
    () => filterTradesBySide(trades, sideFilter).map((t, idx) => ({ ...t, id: t.id ?? idx + 1 })),
    [trades, sideFilter],
  )
  const periods = backtesting?.periods || []
  const domPeriod = periodBy(periods, 'dom_2024_2026')
  const concentration = concentrationFromTrades(trades)
  const equityPoints = useMemo(() => (backtesting?.equity || [])
    .filter((row) => Array.isArray(row) && row.length >= 2)
    .map((row) => ({
      timestamp: parseUtcMs(row[0]),
      equity: row[1],
      drawdown_pct: row.length >= 3 && isNum(row[2]) ? -Math.abs(row[2]) : undefined,
    }))
    .filter((p) => p.timestamp !== null && isNum(p.equity)), [backtesting])
  const monthly = backtesting?.monthly || []
  const ddSeries = backtesting?.drawdown || []
  const ddValues = ddSeries.map((row) => Array.isArray(row) ? row[1] : null).filter((v) => isNum(v))
  const worstDdSeries = ddValues.length ? Math.max(...ddValues) : null

  const monthlyByYear = useMemo(() => {
    const map = new Map()
    for (const row of monthly) {
      if (!Array.isArray(row) || typeof row[0] !== 'string' || !isNum(row[1])) continue
      const [year, month] = row[0].split('-')
      if (!year || !month) continue
      if (!map.has(year)) map.set(year, {})
      map.get(year)[Number(month) - 1] = row[1]
    }
    return Array.from(map.entries()).sort((a, b) => a[0].localeCompare(b[0]))
  }, [monthly])
  const maxAbsMonth = useMemo(() => {
    let m = 0
    for (const [, months] of monthlyByYear) {
      for (const v of Object.values(months)) m = Math.max(m, Math.abs(v))
    }
    return m || 1
  }, [monthlyByYear])

  const metricRows = [
    ['trades', 'Operaciones'],
    ['pf', 'Profit factor'],
    ['wr', 'Aciertos'],
    ['gan_media', 'Ganancia / pérdida media'],
    ['sharpe', 'Sharpe'],
    ['dd', 'Peor caída'],
    ['ret_dd_anual', 'Ganancia anual / caída'],
    ['estanc_dias', 'Estancamiento'],
    ['racha_perd', 'Racha de pérdidas'],
    ['anual', 'Ganancia anual'],
  ]

  const periodMethodology = (p) => p.methodology || 'cálculo de investigación'

  const allMetricKeys = useMemo(() => {
    const keys = []
    for (const p of periods) {
      for (const k of Object.keys(p.metrics || {})) {
        if (!keys.includes(k)) keys.push(k)
      }
    }
    return keys
  }, [periods])

  return (
    <section className="mp-card mp-results-block" data-testid="backtesting-block" aria-labelledby="mp-bt-title">
      <div className="mp-card-head">
        <div>
          <h2 id="mp-bt-title">Backtesting</h2>
          <p className="mp-note">
            Resultados del backtest de investigación; todas las cifras son simuladas y no son una promesa.
          </p>
        </div>
        <div className="mp-card-chips">
          <StatusBadge stale={entry?.stale || data?.status === 'stale'} error={entry?.error} testId="stale-results" loading={loading} hasData={Boolean(backtesting)} />
          {backtesting?.source && <span className="mp-chip">Fuente: {backtesting.source}</span>}
          {backtesting?.generated_at && <span className="mp-chip">Generado: {formatUtcDateTime(backtesting.generated_at, { withYear: true })}</span>}
        </div>
      </div>

      {loading ? (
        <p className="mp-note">Cargando resultados de backtesting…</p>
      ) : !backtesting ? (
        <div data-testid="backtesting-unavailable">
          <p className="mp-note" style={{ marginBottom: 6 }}>
            <b>Sin resultados de backtesting.</b>{' '}
            No se pudieron cargar los resultados de backtesting
            {data?.reason ? ` (${reasonLabel(data.reason)})` : ''}.
          </p>
          <p className="mp-note">
            {entry?.error
              ? <>El endpoint <code>/api/hourly-flow/model-results</code> no respondió: {entry.error}. El bloque En vivo (simulado) sigue disponible.</>
              : <>El endpoint <code>/api/hourly-flow/model-results</code> no devolvió datos. El bloque En vivo (simulado) sigue disponible.</>}
          </p>
        </div>
      ) : (
        <>
          <div className="mp-warn-card" aria-labelledby="mp-warn-title">
            <h2 id="mp-warn-title">Leer antes de mirar los números</h2>
            {concentration ? (
              <p>
                <b>Pocas operaciones hacen la mayor parte de la ganancia.</b>{' '}
                En las últimas {formatNumber(concentration.count, 0)} operaciones exportadas, las mejores 4 suman{' '}
                <span className="mp-warn-num">{formatSignedPct(concentration.top4Sum, 2)}</span>
                {concentration.share != null && (
                  <> y explican el <span className="mp-warn-num">{formatPlainPct(concentration.share, 1)}</span> de las ganancias positivas</>
                )}.
                Sin esas 4, el total sería <span className="mp-warn-num">{formatSignedPct(concentration.withoutTop4, 2)}</span>.
              </p>
            ) : (
              <p>La exportación no trae operaciones para calcular la concentración.</p>
            )}
            {domPeriod && isNum(domPeriod.metrics?.anual) && (
              <p>
                <b>La expectativa razonable es 6–12 % anual, no el resultado del backtest.</b>{' '}
                El <span className="mp-warn-num">{formatSignedPct(domPeriod.metrics.anual, 2)} anual</span> de 2024–26
                es lo que dio esta muestra; no es una promesa ni el resultado a esperar.
              </p>
            )}
          </div>

          <div className="mp-results-grid">
            <div className="mp-subcard">
              <div className="mp-card-head">
                <h3>Equidad y caída</h3>
                <span className="mp-chip">{periods.find((p) => p.has_dom)?.label || 'periodo principal'}</span>
              </div>
              {equityPoints.length >= 2 ? (
                <EquityCurveChart
                  equity={equityPoints}
                  startingCapital={0}
                  unit="%"
                  dataTestId="backtesting-equity-chart"
                  ariaLabel="Equidad acumulada y caída desde el máximo del backtesting; usá las flechas para recorrer las semanas"
                  formatTime={(ms) => formatUtcDateTime(ms, { withYear: true })}
                />
              ) : (
                <p className="mp-note">Sin serie de equidad disponible.</p>
              )}
              <p className="mp-note" style={{ marginTop: 8 }}>
                {backtesting.equitySource && <>Serie: {backtesting.equitySource} · {formatUtcDateTime(backtesting.equityGeneratedAt, { withYear: true })}. </>}
                {domPeriod?.metrics && (
                  <>
                    Estancamiento de {stagnationText(domPeriod.metrics)}; peor caída {formatPlainPct(domPeriod.metrics.dd, 2)}.
                  </>
                )}
                {worstDdSeries !== null && <> Serie de caída: peor {formatPlainPct(worstDdSeries, 2)}. </>}
                {backtesting.drawdownSource && <>Fuente de la caída: {backtesting.drawdownSource}.</>}
              </p>
            </div>

            <div className="mp-subcard">
              <div className="mp-card-head">
                <h3>Métricas por periodo</h3>
                <span className="mp-chip">{formatNumber(periods.length, 0)} muestras</span>
              </div>
              <div className="mp-table-scroll" role="region" aria-label="Métricas por periodo" tabIndex={0}>
                <table className="mp-metrics-table">
                  <thead>
                    <tr>
                      <th scope="col">Métrica</th>
                      {periods.map((p) => (
                        <th key={p.id} scope="col">
                          {p.label}
                          <span className="mp-sub">{p.has_dom ? 'con DOM' : p.market === 'spot' ? 'spot · sin DOM' : 'sin DOM'}</span>
                          <span className="mp-sub" data-testid={`period-methodology-${p.id}`}>{periodMethodology(p)}</span>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {metricRows.map(([key, label]) => (
                      <tr key={key}>
                        <td>{label}</td>
                        {periods.map((p) => {
                          const m = p.metrics || {}
                          if (key === 'gan_media') {
                            return (
                              <td key={p.id}>
                                <span className="mp-positive">{formatSignedPct(m.gan_media, 2)}</span>
                                <span> / </span>
                                <span className="mp-negative">{formatSignedPct(m.perd_media, 2)}</span>
                              </td>
                            )
                          }
                          if (key === 'estanc_dias') {
                            return <td key={p.id}>{stagnationText(m)}</td>
                          }
                          return <td key={p.id}>{formatMetric(key, m[key])}</td>
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="mp-note" style={{ marginTop: 8 }}>
                2018–19 y 2021–23 no tuvieron DOM (2018–19 es spot); 2024–26 sí tiene DOM.
                Los periodos 2021–23 y 2024–26 usan <b>Nautilus</b> (replay completo); 2018–19 usa <b>cálculo de investigación</b>.
                {' '}Fuente: {backtesting.source || '—'} · generada {formatUtcDateTime(backtesting.generated_at, { withYear: true })}.
              </p>
              <details className="mp-details">
                <summary>Todas las métricas de cada periodo</summary>
                <div className="mp-table-scroll" role="region" aria-label="Todas las métricas por periodo" tabIndex={0}>
                  <table className="mp-metrics-table">
                    <thead>
                      <tr>
                        <th scope="col">Métrica</th>
                        {periods.map((p) => <th key={p.id} scope="col">{p.short_label || p.label}</th>)}
                      </tr>
                    </thead>
                    <tbody>
                      {allMetricKeys.map((key) => (
                        <tr key={key}>
                          <td>{METRIC_LABELS[key] || key}</td>
                          {periods.map((p) => (
                            <td key={p.id}>
                              {formatMetric(key, p.metrics?.[key])}
                              {p.research_metrics && isNum(p.research_metrics[key]) && (
                                <span className="mp-sub">investigación: {formatMetric(key, p.research_metrics[key])}</span>
                              )}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="mp-note" style={{ marginTop: 6 }}>
                  Fuente de todas las métricas: {backtesting.metrics.source || '—'} · generada {formatUtcDateTime(backtesting.metrics.generated_at, { withYear: true })}.
                </p>
              </details>
            </div>
          </div>

          <div className="mp-subcard" style={{ marginTop: 12 }}>
            <div className="mp-card-head">
              <h3>Ganancia mensual por año</h3>
              <span className="mp-chip">% del capital</span>
            </div>
            {monthlyByYear.length === 0 ? (
              <p className="mp-note">Sin desglose mensual en la exportación.</p>
            ) : (
              <div className="mp-heat-wrap" role="region" aria-label="Ganancia mensual por año; se desplaza horizontalmente" tabIndex={0}>
                <table className="mp-heat">
                  <caption className="mp-sr-only">Ganancia mensual en % del capital por año</caption>
                  <thead>
                    <tr>
                      <th scope="col">Año</th>
                      {['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic'].map((m) => <th key={m} scope="col">{m}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {monthlyByYear.map(([year, months]) => (
                      <tr key={year}>
                        <th scope="row">{year}</th>
                        {Array.from({ length: 12 }, (_, idx) => {
                          const v = months[idx]
                          if (!isNum(v)) return <td key={idx} className="mp-heat-empty">—</td>
                          const alpha = Math.min(0.38, 0.05 + (Math.abs(v) / maxAbsMonth) * 0.33)
                          const bg = v >= 0 ? `rgba(34,197,94,${alpha.toFixed(2)})` : `rgba(239,68,68,${alpha.toFixed(2)})`
                          return <td key={idx} style={{ backgroundColor: bg }}>{formatSignedPct(v, 2)}</td>
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <p className="mp-note" style={{ marginTop: 7 }}>
              Verde = mes positivo, rojo = mes negativo; el número con signo siempre está visible.
              {backtesting.monthlySource && <> Fuente: {backtesting.monthlySource} · {formatUtcDateTime(backtesting.monthlyGeneratedAt, { withYear: true })} · {backtesting.monthlyMethodology || 'cálculo de investigación'}.</>}
            </p>
          </div>

          <div className="mp-subcard" style={{ marginTop: 12 }}>
            <div className="mp-card-head">
              <h3>Operaciones del backtesting</h3>
              <span className="mp-chip">
                {formatNumber(trades.length, 0)} exportadas{isNum(backtesting.tradesTotal) ? ` de ${formatNumber(backtesting.tradesTotal, 0)}` : ''}
              </span>
            </div>
            <div className="mp-filter-bar">
              <FilterButtons value={sideFilter} onChange={setSideFilter} testId="backtesting-trade-filter" />
              <span className="mp-note" data-testid="trade-count" role="status">
                Mostrando {formatNumber(filteredTrades.length, 0)} de {formatNumber(trades.length, 0)} operaciones
              </span>
            </div>
            <TradesDetailTable
              trades={filteredTrades}
              columns={MODEL_TRADE_COLUMNS}
              renderCell={BacktestingTradeCell}
              showReasonFilter={false}
              showToolbar={false}
              showFooter={false}
              virtualized={false}
              totalCount={trades.length}
              emptyMessage="Sin operaciones exportadas"
            />
            <p className="mp-note" style={{ marginTop: 7 }}>
              {backtesting.tradesNote || 'Operaciones exportadas por ui_data.json.'}
              {backtesting.tradesSource && <> Fuente: {backtesting.tradesSource} · {formatUtcDateTime(backtesting.tradesGeneratedAt, { withYear: true })} · {backtesting.tradesMethodology || 'cálculo de investigación'}.</>}
              {' '}El replay Nautilus no trae la lista de operaciones en stats.json; esta tabla es la exportación de investigación.
            </p>
          </div>

          {data?.full_replay && <FullReplayBlock fullReplay={data.full_replay} />}
        </>
      )}
    </section>
  )
}

function LiveSimulatedBlock({ entry }) {
  const data = entry?.data
  const loading = !entry?.loaded && !data
  const closed = data?.closed || []
  const open = data?.open || []
  const metrics = useMemo(() => computeLiveMetrics(closed), [closed])
  const [sideFilter, setSideFilter] = useState('all')
  const filtered = useMemo(
    () => filterTradesBySide(closed, sideFilter).map((t, idx) => ({ ...t, id: t.id ?? idx + 1 })),
    [closed, sideFilter],
  )

  const tiles = [
    {
      key: 'closedCount', label: 'Operaciones cerradas',
      help: 'Cantidad de operaciones simuladas cerradas derivadas de /api/hourly-flow/model-trades.',
      kind: 'structural', text: (m) => formatNumber(m.closedCount, 0),
    },
    {
      key: 'profitFactor', label: 'Profit factor',
      help: 'Ganancia bruta dividida por la pérdida bruta de las operaciones cerradas. Con menos de 10 operaciones cerradas se muestra «muestra insuficiente».',
      kind: 'pnl',
      text: (m) => m.insufficientSample ? 'muestra insuficiente' : (isNum(m.profitFactor) ? formatNumber(m.profitFactor, 2) : (m.profitFactor === Infinity ? '∞' : '—')),
      suppressed: (m) => m.insufficientSample,
    },
    {
      key: 'winRate', label: 'Aciertos',
      help: 'Porcentaje de operaciones cerradas con resultado positivo.',
      kind: 'structural', text: (m) => isNum(m.winRate) ? formatPlainPct(m.winRate, 2) : '—',
    },
    {
      key: 'avgWin', label: 'Ganancia media',
      help: 'Resultado medio de las operaciones ganadoras, en % del capital.',
      kind: 'pnl', text: (m) => isNum(m.avgWin) ? formatSignedPct(m.avgWin, 2) : '—',
      tone: (m) => isNum(m.avgWin) ? 'var(--color-positive)' : 'var(--color-text)',
    },
    {
      key: 'avgLoss', label: 'Pérdida media',
      help: 'Resultado medio de las operaciones perdedoras, en % del capital.',
      kind: 'pnl', text: (m) => isNum(m.avgLoss) ? formatSignedPct(m.avgLoss, 2) : '—',
      tone: (m) => isNum(m.avgLoss) ? 'var(--color-negative)' : 'var(--color-text)',
    },
    {
      key: 'maxDrawdownPct', label: 'Caída máxima',
      help: 'Máxima caída desde el máximo previo de la curva simple de operaciones cerradas, en % del capital.',
      kind: 'structural', text: (m) => isNum(m.maxDrawdownPct) ? formatPlainPct(m.maxDrawdownPct, 2) : '—',
      fixedTone: 'var(--color-negative)',
    },
    {
      key: 'stagnation', label: 'Estancamiento',
      help: 'Mayor racha por debajo del máximo previo, en días, entre el cierre de operaciones cerradas.',
      kind: 'structural',
      text: (m) => m.stagnation?.days == null ? '—' : `${formatNumber(m.stagnation.days, 0)} días${m.stagnation.open ? ' · abierto' : m.stagnation.endTs ? ` · hasta ${formatUtcDateTime(m.stagnation.endTs)}` : ''}`,
    },
  ]

  return (
    <section className="mp-card mp-results-block" data-testid="live-simulated-block" aria-labelledby="mp-live-res-title">
      <div className="mp-card-head">
        <div>
          <h2 id="mp-live-res-title">En vivo (simulado)</h2>
          <p className="mp-note">
            Calculado con las operaciones cerradas de <code>GET /api/hourly-flow/model-trades</code>. Todo es simulado; no opera.
          </p>
        </div>
        <div className="mp-card-chips">
          <StatusBadge stale={entry?.stale || data?.status === 'stale'} error={entry?.error} testId="stale-trades-live" loading={loading} hasData={Boolean(data)} />
          <span className="mp-chip mp-chip-sim">Simulado</span>
          {data?.latest_decision_ts && <span className="mp-chip">Última decisión: {formatUtcDateTime(data.latest_decision_ts, { withYear: true })}</span>}
        </div>
      </div>

      {loading ? (
        <p className="mp-note">Cargando operaciones simuladas…</p>
      ) : !data ? (
        <div>
          <p className="mp-note"><b>Sin datos de operaciones simuladas.</b></p>
          {entry?.error && <p className="mp-note">Detalle: {entry.error}</p>}
        </div>
      ) : metrics.noClosedTrades ? (
        <div>
          <p className="mp-live-empty" data-testid="no-closed-trades">Todavía no hay operaciones cerradas</p>
          <p className="mp-note">
            Cuando el modelo cierre su primera operación simulada aparecerá acá con operaciones, profit factor, aciertos,
            ganancia y pérdida media, caída y estancamiento.
            {open.length > 0 && ` Ahora hay ${formatNumber(open.length, 0)} operación abierta simulada que no cuenta como cerrada.`}
          </p>
          {data.status !== 'ok' && data.reason && <p className="mp-note">Estado: {reasonLabel(data.reason)}.</p>}
        </div>
      ) : (
        <>
          <MetricsGrid metrics={metrics} degraded={false} tiles={tiles} columns={3} />
          {metrics.insufficientSample && (
            <p className="mp-note" style={{ marginTop: 8 }}>
              Con menos de 10 operaciones cerradas no se muestran ratios: <b>muestra insuficiente</b>.
            </p>
          )}
          {metrics.incompleteCount > 0 && (
            <p className="mp-note" style={{ marginTop: 8 }}>
              {formatNumber(metrics.incompleteCount, 0)} operación(es) cerrada(s) sin resultado conocido
              (precio pendiente, provisional o funding incompleto); no se cuentan como 0.
            </p>
          )}
          {open.length > 0 && (
            <p className="mp-note" style={{ marginTop: 8 }}>
              Hay {formatNumber(open.length, 0)} operación abierta simulada que no cuenta como cerrada.
            </p>
          )}
          {data.status !== 'ok' && data.reason && <p className="mp-note">Estado: {reasonLabel(data.reason)}.</p>}
          <div className="mp-subcard" style={{ marginTop: 12 }}>
            <div className="mp-card-head">
              <h3>Operaciones cerradas</h3>
              <span className="mp-chip">{formatNumber(closed.length, 0)} cerradas</span>
            </div>
            <div className="mp-filter-bar">
              <FilterButtons value={sideFilter} onChange={setSideFilter} testId="live-trade-filter" labels={{ all: 'Todas', long: 'Largos', short: 'Cortos' }} />
              <span className="mp-note" data-testid="live-trade-count" role="status">
                Mostrando {formatNumber(filtered.length, 0)} de {formatNumber(closed.length, 0)} operaciones
              </span>
            </div>
            <TradesDetailTable
              trades={filtered}
              columns={LIVE_TRADE_COLUMNS}
              renderCell={LiveTradeCell}
              showReasonFilter={false}
              showToolbar={false}
              showFooter={false}
              virtualized={false}
              totalCount={closed.length}
              emptyMessage="Todavía no hay operaciones cerradas"
            />
          </div>
        </>
      )}
    </section>
  )
}

export default function ModelResultsTab({ state }) {
  return (
    <div className="mp-stack">
      <BacktestingBlock entry={state.results} />
      <LiveSimulatedBlock entry={state.trades} />
    </div>
  )
}

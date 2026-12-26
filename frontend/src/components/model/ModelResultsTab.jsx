import { useMemo, useState } from 'react'
import { formatNumber } from '../../utils/format'
import MetricsGrid from '../nautilus/MetricsGrid'
import TradesDetailTable from '../nautilus/TradesDetailTable'
import ModelEquityChart from './ModelEquityChart'
import {
  computeLiveMetrics,
  concentrationStats,
  filterTradesBySide,
  formatExposurePct,
  formatPlainPct,
  formatPriceValue,
  formatSide,
  formatSignedPct,
  formatUtcDate,
  formatUtcDateTime,
  formatUtcDateTimeNoUtc,
  isNum,
  parseUtcMs,
  periodCostNote,
  reasonLabel,
  resolvePeriodView,
} from './modelFormat'
import { StatusBadge } from './ModelParts'

const METRIC_INFO = {
  dias: { label: 'Días', desc: 'Días con datos en el periodo.' },
  total: { label: 'Ganancia total', desc: 'Resultado acumulado en % del capital, curva simple sin capitalizar.' },
  anual: { label: 'Ganancia anual', desc: 'Resultado anual simple: ganancia total prorrateada por año.' },
  anual_compuesto: { label: 'Ganancia anual compuesta', desc: 'Ganancia anual si se reinvierte cada día.' },
  compuesto_total: { label: 'Ganancia compuesta', desc: 'Resultado total reinvirtiendo cada día.' },
  sharpe: { label: 'Sharpe', desc: 'Retorno ajustado por volatilidad (mayor es mejor).' },
  sharpe_diario: { label: 'Sharpe diario', desc: 'Sharpe calculado con retornos diarios.' },
  sortino: { label: 'Sortino', desc: 'Retorno ajustado por la volatilidad de las caídas (mayor es mejor).' },
  dd: { label: 'Peor caída', desc: 'Máxima caída de pico a valle, en % del capital.' },
  dd_diario: { label: 'Peor caída diaria', desc: 'Máxima caída usando retornos diarios.' },
  ret_dd_anual: { label: 'Ganancia anual / caída', desc: 'Cuántas veces la ganancia anual cubre la peor caída.' },
  ret_total_dd: { label: 'Ganancia total / caída', desc: 'Cuántas veces la ganancia total cubre la peor caída.' },
  estanc_dias: { label: 'Estancamiento (días)', desc: 'Mayor racha de días por debajo del máximo previo.' },
  estanc_fin: { label: 'Fin del estancamiento', desc: 'Fecha en que terminó esa racha.' },
  estanc_inicio: { label: 'Inicio del estancamiento', desc: 'Fecha en que empezó esa racha.' },
  estanc_abierto: { label: 'Estancamiento abierto', desc: 'Indica si la racha seguía abierta al cierre del periodo.' },
  trades: { label: 'Operaciones', desc: 'Cantidad de operaciones cerradas.' },
  por_mes: { label: 'Operaciones / mes', desc: 'Promedio de operaciones cerradas por mes.' },
  largos: { label: 'Largos', desc: 'Cantidad de operaciones cerradas en largo; su profit factor está en PF largos.' },
  cortos: { label: 'Cortos', desc: 'Cantidad de operaciones cerradas en corto; su profit factor está en PF cortos.' },
  wr: { label: 'Aciertos', desc: 'Porcentaje de operaciones ganadoras.' },
  pf: { label: 'Profit factor', desc: 'Ganancia bruta dividida por la pérdida bruta (veces).' },
  gan_media: { label: 'Ganancia media', desc: 'Resultado medio de las operaciones ganadoras, en % del capital.' },
  perd_media: { label: 'Pérdida media', desc: 'Resultado medio de las operaciones perdedoras, en % del capital.' },
  mejor: { label: 'Mejor operación', desc: 'Mayor ganancia de una sola operación, en % del capital.' },
  peor: { label: 'Peor operación', desc: 'Mayor pérdida de una sola operación, en % del capital.' },
  dur_med_h: { label: 'Duración mediana (h)', desc: 'Mediana de horas que dura una operación.' },
  dur_media_h: { label: 'Duración media (h)', desc: 'Promedio de horas que dura una operación.' },
  racha_perd: { label: 'Racha de pérdidas', desc: 'Mayor cantidad de operaciones perdedoras seguidas.' },
  meses_pos: { label: 'Meses positivos', desc: 'Cantidad de meses cerrados con ganancia.' },
  meses: { label: 'Meses', desc: 'Cantidad de meses con datos.' },
  mejor_mes: { label: 'Mejor mes', desc: 'Mayor ganancia mensual, en % del capital.' },
  peor_mes: { label: 'Peor mes', desc: 'Mayor pérdida mensual, en % del capital.' },
  expo_media: { label: 'Exposición media', desc: 'Exposición media del capital durante el periodo.' },
  tiempo_en_mercado: { label: 'Tiempo en mercado', desc: 'Porcentaje del periodo con posición abierta.' },
  ajustes: { label: 'Ajustes', desc: 'Cantidad de cambios de posición del modelo.' },
  pf_largos: { label: 'PF largos', desc: 'Profit factor solo de las operaciones largas.' },
  pf_cortos: { label: 'PF cortos', desc: 'Profit factor solo de las operaciones cortas.' },
  trades_por_regla: { label: 'Trades por regla', desc: 'Cantidad de operaciones por cada una de las 12 reglas.' },
  ordenes_nautilus: { label: 'Órdenes Nautilus', desc: 'Órdenes ejecutadas por el motor Nautilus.' },
  comisiones: { label: 'Comisiones', desc: 'Comisiones pagadas, en % del capital.' },
  funding_pagado: { label: 'Funding pagado', desc: 'Funding neto pagado, en % del capital (negativo = cobrado).' },
}

const METRIC_LABELS = Object.fromEntries(Object.entries(METRIC_INFO).map(([key, info]) => [key, info.label]))
const SIGNED_PCT_KEYS = new Set(['total', 'anual', 'anual_compuesto', 'compuesto_total', 'gan_media', 'perd_media', 'mejor', 'peor', 'mejor_mes', 'peor_mes', 'funding_pagado'])
const PLAIN_PCT_KEYS = new Set(['dd', 'dd_diario', 'wr', 'expo_media', 'tiempo_en_mercado', 'comisiones'])
const RATIO_KEYS = new Set(['pf', 'sharpe', 'sharpe_diario', 'sortino', 'por_mes', 'ret_dd_anual', 'ret_total_dd', 'pf_largos', 'pf_cortos', 'dur_media_h'])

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
  if (RATIO_KEYS.has(key)) return formatNumber(value, 2)
  if (key === 'dur_med_h') return formatNumber(value, Number.isInteger(value) ? 0 : 2)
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

function BacktestingTradeCell(col, trade) {
  switch (col.key) {
    case 'id':
      return <span style={{ color: 'var(--color-text-muted)' }}>{trade.id ?? '—'}</span>
    case 'open':
      return <span className="mp-mono">{formatUtcDateTimeNoUtc(trade.open)}</span>
    case 'close':
      return <span className="mp-mono">{formatUtcDateTimeNoUtc(trade.close)}</span>
    case 'side': {
      const sideLabel = formatSide(trade.side)
      return (
        <span style={{ color: sideLabel === 'Largo' ? 'var(--color-positive)' : sideLabel === 'Corto' ? 'var(--color-negative)' : 'var(--color-neutral)', fontWeight: 650 }}>
          {sideLabel}
        </span>
      )
    }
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
  { key: 'open', label: 'Apertura (UTC)', width: 148, align: 'left', sortable: true },
  { key: 'close', label: 'Cierre (UTC)', width: 148, align: 'left', sortable: true },
  { key: 'side', label: 'Lado', width: 68, align: 'left', sortable: false },
  { key: 'hours', label: 'Horas', width: 58, align: 'right', sortable: true },
  { key: 'entry', label: 'Entrada', width: 88, align: 'right', sortable: false },
  { key: 'exit', label: 'Salida', width: 88, align: 'right', sortable: false },
  { key: 'max_exposure', label: 'Exposición máx.', width: 112, align: 'right', sortable: false },
  { key: 'pnl_pct', label: 'Resultado', width: 92, align: 'right', sortable: true },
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
  const [selectedPeriodId, setSelectedPeriodId] = useState(null)
  const periods = backtesting?.periods || []
  const defaultPeriod = periodBy(periods, 'dom_2024_2026')
    || periods.find((p) => p.has_dom)
    || periods[0]
    || null
  const domPeriod = periodBy(periods, 'dom_2024_2026') || defaultPeriod
  const activePeriodId = selectedPeriodId && periods.some((p) => p.id === selectedPeriodId)
    ? selectedPeriodId
    : (defaultPeriod?.id || null)
  const selectedPeriod = periodBy(periods, activePeriodId) || defaultPeriod
  const view = useMemo(
    () => resolvePeriodView(backtesting, activePeriodId),
    [backtesting, activePeriodId],
  )
  const domView = useMemo(() => resolvePeriodView(backtesting, 'dom_2024_2026'), [backtesting])
  const warningTrades = (domView.trades.length > 0 ? domView.trades : view.trades) || []
  const concentration = useMemo(() => concentrationStats(warningTrades, 10), [warningTrades])
  const trades = view.trades
  // Some periods export only metrics: the trade count without the list.
  const unlisted = trades.length === 0 && selectedPeriod?.metrics?.trades > 0 ? selectedPeriod.metrics.trades : null
  const filteredTrades = useMemo(
    () => filterTradesBySide(trades, sideFilter).map((t, idx) => ({ ...t, id: t.id ?? idx + 1 })),
    [trades, sideFilter],
  )
  const monthly = view.monthly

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
  const selectedCostNote = periodCostNote(selectedPeriod)
  const friendlySource = 'Fuente: '
    + `${periodMethodology(selectedPeriod || {})}, `
    + formatUtcDate(selectedPeriod?.generated_at || backtesting?.generated_at)
  const warningPeriodLabel = domPeriod?.label || selectedPeriod?.label || 'el periodo'
  const selectedLabel = selectedPeriod?.label || 'periodo seleccionado'

  const allMetricKeys = useMemo(() => {
    const keys = []
    const ordered = Object.keys(METRIC_INFO)
    for (const p of periods) {
      for (const k of Object.keys(p.metrics || {})) {
        if (!keys.includes(k)) keys.push(k)
      }
    }
    return keys.sort((a, b) => {
      const ia = ordered.indexOf(a)
      const ib = ordered.indexOf(b)
      return (ia < 0 ? 999 : ia) - (ib < 0 ? 999 : ib)
    })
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
          {selectedPeriod && <span className="mp-chip">{friendlySource}</span>}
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
          {periods.length > 0 && (
            <div className="mp-filters mp-period-selector" role="group" aria-label="Periodo" data-testid="period-selector">
              {periods.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  className="mp-fbtn"
                  aria-pressed={activePeriodId === p.id ? 'true' : 'false'}
                  onClick={() => setSelectedPeriodId(p.id)}
                >
                  {p.label}
                </button>
              ))}
            </div>
          )}
          <div className="mp-warn-card" aria-labelledby="mp-warn-title">
            <h2 id="mp-warn-title">Leer antes de mirar los números</h2>
            {concentration ? (
              <p>
                <b>Pocas operaciones hacen la mayor parte de la ganancia.</b>{' '}
                En las {formatNumber(concentration.count, 0)} operaciones de {warningPeriodLabel}, el total es{' '}
                <span className="mp-warn-num">{formatSignedPct(concentration.total, 2)}</span>; las{' '}
                {formatNumber(concentration.topCount, 0)} mejores suman{' '}
                <span className="mp-warn-num">{formatSignedPct(concentration.topSum, 2)}</span> y las otras{' '}
                {formatNumber(concentration.count - concentration.topCount, 0)} quedan en{' '}
                <span className="mp-warn-num">{formatSignedPct(concentration.rest, 2)}</span>.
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
                <span className="mp-chip">{selectedLabel}</span>
              </div>
              {view.equity.length >= 2 ? (
                <ModelEquityChart
                  equity={view.equity}
                  metrics={selectedPeriod?.metrics}
                  periodId={activePeriodId}
                  ariaLabel={`Equidad acumulada y caída desde el máximo de ${selectedLabel} en porcentaje; usá las flechas para recorrer los días`}
                />
              ) : (
                <p className="mp-note">Sin serie de equidad disponible para {selectedLabel}.</p>
              )}
              <p className="mp-note" style={{ marginTop: 8 }}>
                {selectedLabel}: curva simple, sin capitalizar, 1x{selectedCostNote ? `, ${selectedCostNote}` : ''}; cierres diarios.
                {selectedPeriod?.metrics && (
                  <>
                    {' '}Estancamiento de {stagnationText(selectedPeriod.metrics)}; peor caída {formatPlainPct(selectedPeriod.metrics.dd, 2)}.
                  </>
                )}
                {' '}{friendlySource}.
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
                      {periods.map((p) => {
                        const context = p.has_dom ? 'con DOM' : p.market === 'spot' ? 'spot · sin DOM' : 'sin DOM'
                        return (
                          <th key={p.id} scope="col">
                            <span className="mp-period-name">{p.short_label || p.label}</span>
                            <span className="mp-sub">
                              {context}
                              {' · '}
                              <span data-testid={`period-methodology-${p.id}`}>{periodMethodology(p)}</span>
                            </span>
                          </th>
                        )
                      })}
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
                {' '}{friendlySource}.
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
                      {allMetricKeys.map((key) => {
                        const info = METRIC_INFO[key]
                        return (
                          <tr key={key}>
                            <td>
                              <span>{info?.label || METRIC_LABELS[key] || key}</span>
                              {info?.desc && <span className="mp-sub mp-metric-desc">{info.desc}</span>}
                            </td>
                            {periods.map((p) => (
                              <td key={p.id}>
                                {formatMetric(key, p.metrics?.[key])}
                                {p.research_metrics && isNum(p.research_metrics[key]) && (
                                  <span className="mp-sub">investigación: {formatMetric(key, p.research_metrics[key])}</span>
                                )}
                              </td>
                            ))}
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
                <p className="mp-note" style={{ marginTop: 6 }}>
                  Valores en % del capital salvo los ratios (veces) y duraciones (horas); la línea «investigación» compara con el cálculo original cuando existe.
                </p>
              </details>
            </div>
          </div>

          <div className="mp-subcard" style={{ marginTop: 12 }}>
            <div className="mp-card-head">
              <h3>Ganancia mensual por año</h3>
              <span className="mp-chip">% del capital · {selectedLabel}</span>
            </div>
            {monthlyByYear.length === 0 ? (
              <p className="mp-note">Sin desglose mensual en la exportación para {selectedLabel}.</p>
            ) : (
              <div className="mp-heat-wrap" role="region" aria-label="Ganancia mensual por año; se desplaza horizontalmente" tabIndex={0}>
                <table className="mp-heat">
                  <caption className="mp-sr-only">Ganancia mensual en % del capital por año ({selectedLabel})</caption>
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
              Verde = mes positivo, rojo = mes negativo; el número con signo siempre está visible. {friendlySource}.
            </p>
          </div>

          <div className="mp-subcard" style={{ marginTop: 12 }}>
            <div className="mp-card-head">
              <h3>Operaciones del backtesting</h3>
              {unlisted === null && (
                <span className="mp-chip">
                  {formatNumber(trades.length, 0)} operaciones{view.tradesTotal && view.tradesTotal !== trades.length ? ` de ${formatNumber(view.tradesTotal, 0)}` : ''} · {selectedLabel}
                </span>
              )}
            </div>
            {unlisted !== null ? (
              <p className="mp-note">
                {formatNumber(unlisted, 0)} operaciones; el detalle no está disponible para este período.
              </p>
            ) : (
              <>
                <div className="mp-filter-bar">
                  <FilterButtons value={sideFilter} onChange={setSideFilter} testId="backtesting-trade-filter" />
                  <span className="mp-note" data-testid="trade-count" role="status">
                    Mostrando {formatNumber(filteredTrades.length, 0)} de {formatNumber(trades.length, 0)} operaciones
                  </span>
                </div>
                <div data-testid="backtesting-trades">
                  <TradesDetailTable
                    trades={filteredTrades}
                    columns={MODEL_TRADE_COLUMNS}
                    renderCell={BacktestingTradeCell}
                    showReasonFilter={false}
                    showToolbar={false}
                    showFooter={false}
                    virtualized={false}
                    spreadWidth
                    totalCount={trades.length}
                    emptyMessage="Sin operaciones en la exportación para este periodo"
                  />
                </div>
                <p className="mp-note" style={{ marginTop: 7 }}>
                  Operaciones según {view.tradesMethodology || 'cálculo de investigación'}; resultado por operación en % del capital,
                  curva simple sin capitalizar. {friendlySource}.
                </p>
              </>
            )}
          </div>

          <details className="mp-details mp-technical-details" data-testid="technical-details">
            <summary>Detalle técnico</summary>
            <p className="mp-note">
              Fuente de resultados: {backtesting.source || '—'} · generado {formatUtcDateTime(backtesting.generated_at, { withYear: true })}.
            </p>
            <p className="mp-note">
              Periodos: {periods.map((p) => `${p.label} (${p.source || '—'}, ${formatUtcDateTime(p.generated_at, { withYear: true })})`).join(' · ')}.
            </p>
            <p className="mp-note">
              Series y operaciones: {view.equitySource || '—'} · {view.monthlySource || '—'} · {view.tradesSource || '—'}.
              {' '}Métricas base: {backtesting.metrics.source || '—'} · generada {formatUtcDateTime(backtesting.metrics.generated_at, { withYear: true })}.
            </p>
            {backtesting.note && <p className="mp-note">Nota de la exportación: {backtesting.note}</p>}
            {data?.full_replay && <FullReplayBlock fullReplay={data.full_replay} />}
          </details>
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
      help: 'Cantidad de operaciones simuladas que ya cerraron.',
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
            Calculado con las operaciones simuladas que ya cerraron. Todo es simulado; no opera.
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

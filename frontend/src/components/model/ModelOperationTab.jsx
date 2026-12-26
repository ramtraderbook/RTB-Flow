import { Link } from 'react-router-dom'
import ModelHistoryChart from './ModelHistoryChart'
import SelectedHourReadout from './SelectedHourReadout'
import {
  DecisionsTable,
  OpenPositionCard,
  StatusBadge,
} from './ModelParts'
import { formatNumber } from '../../utils/format'
import {
  decisionRows,
  exitLegendRows,
  exitOutcomeText,
  formatExposurePct,
  formatPlainPct,
  formatScoreValue,
  formatUtcDateTime,
  isNum,
  normalizeSide,
  sideFromExposure,
  sourceMix,
} from './modelFormat'

function exitSegments(side) {
  if (side === 'long') {
    return [
      { key: 'exit-0-20', left: 0, width: 20, cls: 'mp-seg-exit' },
      { key: 'exit-20-40', left: 20, width: 20, cls: 'mp-seg-exit' },
      { key: 'warn-40-50', left: 40, width: 10, cls: 'mp-seg-warn' },
      { key: 'warn-50-60', left: 50, width: 10, cls: 'mp-seg-warn' },
      { key: 'stay-60-80', left: 60, width: 20, cls: 'mp-seg-stay' },
      { key: 'entry-long', left: 80, width: 20, cls: 'mp-seg-entry-long' },
    ]
  }
  if (side === 'short') {
    return [
      { key: 'entry-short', left: 0, width: 20, cls: 'mp-seg-entry-short' },
      { key: 'stay-20-40', left: 20, width: 20, cls: 'mp-seg-stay' },
      { key: 'warn-40-50', left: 40, width: 10, cls: 'mp-seg-warn' },
      { key: 'warn-50-60', left: 50, width: 10, cls: 'mp-seg-warn' },
      { key: 'exit-60-80', left: 60, width: 20, cls: 'mp-seg-exit' },
      { key: 'exit-80-100', left: 80, width: 20, cls: 'mp-seg-exit' },
    ]
  }
  return [
    { key: 'entry-short', left: 0, width: 20, cls: 'mp-seg-entry-short' },
    { key: 'flat-mid', left: 20, width: 60, cls: 'mp-seg-flat' },
    { key: 'entry-long', left: 80, width: 20, cls: 'mp-seg-entry-long' },
  ]
}

function ExitThresholdsCard({ tradesEntry, scoreEntry, selectedHour }) {
  const data = tradesEntry?.data
  const openTrade = data?.open?.[0] || null
  const score = scoreEntry?.data
  const scoreOk = score?.status === 'ok' && isNum(score.score_percentile)
  const currentValue = scoreOk ? score.score_percentile : (selectedHour?.score_status === 'ok' ? selectedHour.score_percentile : null)
  const side = normalizeSide(openTrade?.side) || sideFromExposure(openTrade?.exposure)
  const rows = exitLegendRows(side)
  const segments = exitSegments(side)
  const sideWord = side === 'short' ? 'corta' : side === 'long' ? 'larga' : ''
  return (
    <section className="mp-card" aria-labelledby="mp-exit-title">
      <div className="mp-card-head">
        <h2 id="mp-exit-title">Qué haría salir</h2>
        <span className="mp-chip mp-chip-warn">sin stop fijo</span>
      </div>
      {!openTrade ? (
        <>
          <p className="mp-note">
            Sin operación abierta: no hay umbrales de salida activos; solo zonas de entrada.
          </p>
          <div
            className="mp-exit-track"
            data-side="flat"
            role="img"
            aria-label={currentValue === null
              ? 'Escala de puntaje 0 a 100 sin lectura actual. Sin posición: zonas de entrada corta de 0 a 20 y larga de 80 a 100.'
              : `Escala de puntaje 0 a 100. Ahora en ${formatScoreValue(currentValue)}. Sin posición: zonas de entrada corta de 0 a 20 y larga de 80 a 100.`}
          >
            {segments.map((seg) => (
              <div
                key={seg.key}
                className={`mp-exit-seg ${seg.cls}`}
                style={{ left: `${seg.left}%`, width: `${seg.width}%` }}
              />
            ))}
            {isNum(currentValue) && <div className="mp-exit-needle" style={{ left: `${Math.max(0, Math.min(100, currentValue))}%` }} />}
          </div>
          <div className="mp-exit-axis" aria-hidden="true">
            {[0, 20, 80, 100].map((m) => <span key={m} style={{ left: `${m}%` }}>{m}</span>)}
          </div>
          <div className="mp-exit-legend">
            {rows.map((row) => (
              <div key={row.label}><span>{row.label}</span><b>{row.text}</b></div>
            ))}
          </div>
          {isNum(currentValue) && (
            <p className="mp-tiny" style={{ marginTop: 7 }}>{exitOutcomeText(null, currentValue)}</p>
          )}
        </>
      ) : (
        <>
          <p className="mp-note">
            Umbrales por regla para la operación {sideWord} actual.
            El puntaje de la decisión decide; el valor de ahora{isNum(currentValue) ? ` (${formatScoreValue(currentValue)})` : ''} es solo la lectura horaria.
          </p>
          <div
            className="mp-exit-track"
            data-side={side || 'flat'}
            role="img"
            aria-label={currentValue === null
              ? `Escala de puntaje 0 a 100 sin lectura actual para la operación ${sideWord}.`
              : `Escala de puntaje 0 a 100 para la operación ${sideWord}. Ahora en ${formatScoreValue(currentValue)}.`}
          >
            {segments.map((seg) => (
              <div
                key={seg.key}
                className={`mp-exit-seg ${seg.cls}`}
                style={{ left: `${seg.left}%`, width: `${seg.width}%` }}
              />
            ))}
            {isNum(currentValue) && <div className="mp-exit-needle" style={{ left: `${Math.max(0, Math.min(100, currentValue))}%` }} />}
          </div>
          <div className="mp-exit-axis" aria-hidden="true">
            {[0, 20, 40, 50, 60, 80, 100].map((m) => <span key={m} style={{ left: `${m}%` }}>{m}</span>)}
          </div>
          <div className="mp-exit-legend">
            {rows.map((row) => {
              const stay = row.exits.length === 0 && row.entry === null && side && isNum(openTrade.exposure)
              const text = stay
                ? `${row.text} · sigue ${side === 'short' ? 'corto' : 'largo'} ${formatNumber(Math.abs(openTrade.exposure) * 100, 1)} %`
                : row.text
              return (
                <div key={row.label}><span>{row.label}</span><b>{text}</b></div>
              )
            })}
          </div>
          <p className="mp-tiny" style={{ marginTop: 7 }}>
            Regla larga: sale si el puntaje cae por debajo de su salida (40/50/60). Regla corta: sale si el puntaje
            supera 100 − salida (60/50/40). La API entrega el conteo total de reglas por lado, no cuántas reglas salen
            por cada umbral; por eso no se estima ese número. La escala se recalcula con la volatilidad de 30 días.
          </p>
          {isNum(currentValue) ? (
            <div className="mp-alert-inline">
              Puntaje horario actual: {formatScoreValue(currentValue)}. {exitOutcomeText(side, currentValue)}
              {scoreOk && score.next_decision_ts ? ` Próxima decisión: ${formatUtcDateTime(score.next_decision_ts)}.` : ''}
              {' '}Los umbrales son orientativos: la salida se evalúa en la próxima decisión cada 4 h.
            </div>
          ) : (
            <p className="mp-note" style={{ marginTop: 7 }}>Sin puntaje actual: no se puede ubicar la escala; la última posición conocida se conserva.</p>
          )}
        </>
      )}
    </section>
  )
}

function ResultsRestStrip({ resultsEntry }) {
  const data = resultsEntry?.data
  const bt = data?.backtesting
  const dom = bt?.periods?.find((p) => p.id === 'dom_2024_2026')
  if (!bt || !dom) {
    return (
      <div className="mp-rest-strip">
        <span>El resto, compacto: los resultados completos no están disponibles.</span>
        <Link className="mp-arrow-link" to="/modelo?tab=resultados">Ver resultados completos →</Link>
      </div>
    )
  }
  const m = dom.metrics || {}
  return (
    <div className="mp-rest-strip">
      <span>El resto, compacto · {dom.label}:</span>
      <span><b>{formatNumber(m.trades, 0)}</b> operaciones</span>
      <span>PF <b>{isNum(m.pf) ? formatNumber(m.pf, 2) : '—'}</b></span>
      <span>aciertos <b>{isNum(m.wr) ? formatPlainPct(m.wr, 2) : '—'}</b></span>
      <span>peor caída <b>{isNum(m.dd) ? formatPlainPct(m.dd, 2) : '—'}</b></span>
      <span>Sharpe <b>{isNum(m.sharpe) ? formatNumber(m.sharpe, 2) : '—'}</b></span>
      <Link className="mp-arrow-link" to="/modelo?tab=resultados">Ver resultados completos →</Link>
    </div>
  )
}

export default function ModelOperationTab({ state, hours, selectedIndex, onSelect, selectedHour }) {
  const trades = state.trades?.data
  const openTrade = trades?.open?.[0] || null
  const markers = []
  if (openTrade?.entry_ts && isNum(openTrade.entry_price)) {
    markers.push({ ts: openTrade.entry_ts, price: openTrade.entry_price, label: 'Entrada', color: 'var(--color-negative)' })
  }
  for (const add of openTrade?.additions || []) {
    if (add.ts && isNum(add.price)) markers.push({ ts: add.ts, price: add.price, label: 'Ampliación', color: 'var(--color-warning)' })
  }
  const decisions = decisionRows(hours)
  const decisionsCount = decisions.length
  const mix = sourceMix(hours)
  const first = hours[0]
  const last = hours[hours.length - 1]
  const latestDecision = decisions[0]?.decision_ts || null
  const stale = state.trades?.stale || trades?.status === 'stale'

  return (
    <div className="mp-tab">
      <div className="mp-page-head">
        <div>
          <p className="mp-eyebrow">En vivo · seguimiento de la operación</p>
          <h1>La operación, paso a paso</h1>
          <p>
            Primero la operación abierta y lo que la haría salir; después el gráfico y el registro de decisiones cada
            4 horas. Todo es simulado y hasta {selectedHour?.hour_ts ? formatUtcDateTime(selectedHour.hour_ts) : 'la última hora disponible'}.
          </p>
        </div>
        <div className="mp-stamp">
          Lectura horaria: {selectedHour?.hour_ts ? formatUtcDateTime(selectedHour.hour_ts) : '—'}<br />
          {openTrade ? `Posición: ${formatExposurePct(openTrade.exposure)} · 1x` : 'Sin operación abierta'}
        </div>
      </div>

      {stale && (
        <div className="mp-state-banner" role="status">
          <b>Datos atrasados:</b> {state.trades?.error || 'la operación puede estar desactualizada'}.
          Los valores marcados como desactualizados pueden haber cambiado.
        </div>
      )}

      <div className="mp-op-top">
        <OpenPositionCard tradesEntry={state.trades} scoreEntry={state.score} detailed />
        <ExitThresholdsCard tradesEntry={state.trades} scoreEntry={state.score} selectedHour={selectedHour} />
      </div>

      <div className="mp-op-main">
        <section className="mp-card" aria-labelledby="mp-op-chart-title">
          <div className="mp-card-head">
            <h2 id="mp-op-chart-title">Precio, entrada y tamaño</h2>
            <div className="mp-chart-legend" aria-hidden="true">
              <span><i className="mp-lg-line" style={{ color: 'var(--color-text)' }} />Precio</span>
              {openTrade?.entry_ts && isNum(openTrade.entry_price) && <span><i className="mp-lg-dash" style={{ color: 'var(--color-negative)' }} />Entrada {formatNumber(openTrade.entry_price, 1)}</span>}
              {openTrade?.additions?.length > 0 && <span><i className="mp-lg-dash" style={{ color: 'var(--color-warning)' }} />Ampliación</span>}
              <span><i className="mp-lg-bar" style={{ color: 'var(--color-negative)' }} />Tamaño corto</span>
              <span><i className="mp-lg-bar" style={{ color: 'var(--color-positive)' }} />Tamaño largo</span>
              {mix.recalculated > 0 && <span><i className="mp-lg-rec" />Recalculada</span>}
            </div>
          </div>
          <p className="mp-note" style={{ marginBottom: 8 }}>
            {first && last ? `${formatUtcDateTime(first.hour_ts)} → ${formatUtcDateTime(last.hour_ts)}.` : 'Sin ventana cargada.'}
            {' '}Puntero o ← → con el teclado para ver precio, tamaño y resultado abierto en cada hora.
          </p>
          <SelectedHourReadout hour={selectedHour} showSourceTag={mix.mixed} />
          <ModelHistoryChart
            hours={hours}
            selectedIndex={selectedIndex}
            onSelect={onSelect}
            showScore={false}
            markers={markers}
            label="Gráfico de precio y tamaño de la posición de los últimos 7 días"
          />
          <p className="mp-note" style={{ marginTop: 8 }}>
            La línea punteada marca la entrada y las ampliaciones de la operación abierta si caen en la ventana.
            La posición cambia solo en las decisiones de cada 4 h. Sin stop fijo: la salida depende del puntaje.
          </p>
        </section>

        <section className="mp-card" aria-labelledby="mp-log-title">
          <div className="mp-card-head">
            <h2 id="mp-log-title">Decisiones cada 4 horas</h2>
            <div className="mp-card-chips">
              <StatusBadge stale={state.history?.stale} error={state.history?.error} testId="stale-operation-history" loading={!state.history?.loaded && !state.history?.data} hasData={Boolean(state.history?.data)} />
              <span className="mp-chip">{formatNumber(decisionsCount, 0)} {decisionsCount === 1 ? 'decisión' : 'decisiones'}</span>
            </div>
          </div>
          <p className="mp-note" style={{ marginBottom: 8 }}>
            {first && last ? `${formatUtcDateTime(first.hour_ts)} → ${formatUtcDateTime(last.hour_ts)}` : 'Sin ventana'} · más recientes arriba
            {latestDecision ? ` · última decisión ${formatUtcDateTime(latestDecision)}` : ''}.
          </p>
          <DecisionsTable hours={hours} />
          <p className="mp-tiny" data-testid="recalculated-count" style={{ marginTop: 7 }}>
            {mix.recalculated > 0
              ? `${mix.recalculated} de ${mix.total} horas recalculadas (reconstruidas con datos hasta esa hora); las decisiones usan la última lectura disponible de cada hora.`
              : 'Todas las horas de la ventana son en vivo.'}
          </p>
          <p className="mp-tiny" style={{ marginTop: 7 }}>
            Puntaje y precio son la lectura de esa hora UTC; la posición es la que queda tras la decisión. Las reglas
            son las 12 combinaciones de entrada (80/85/90/95 o 20/15/10/5) × salida (40/50/60). La API entrega el conteo
            de reglas, no el voto individual.
          </p>
        </section>
      </div>

      <ResultsRestStrip resultsEntry={state.results} />

      <p className="mp-note" style={{ marginTop: 10 }}>
        Cómo se lee el registro: cada 4 h las 12 reglas votan con el puntaje de esa hora. Las reglas cortas salen
        cuando el puntaje supera su umbral (100 − salida); las largas salen cuando cae por debajo de la salida. El
        promedio de las posiciones, escalado por volatilidad, es la posición (0–100 % del capital, sin apalancamiento).
        Sin stop fijo: la salida se decide por el puntaje en cada decisión (larga: puntaje &lt; 40/50/60; corta:
        puntaje &gt; 60/50/40 = 100 − salida).
      </p>
    </div>
  )
}

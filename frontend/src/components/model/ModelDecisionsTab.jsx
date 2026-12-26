import { Link } from 'react-router-dom'
import ModelHistoryChart from './ModelHistoryChart'
import SelectedHourReadout from './SelectedHourReadout'
import {
  ContributionsCard,
  DecisionVotesCard,
  EstimateCard,
  GaugeLarge,
  InputsCard,
  StatusBadge,
} from './ModelParts'
import {
  decisionStatusLabel,
  formatExposurePct,
  formatScoreValue,
  formatUtcDateTime,
  gaugeSideText,
  scoreLabelColor,
  scoreReason,
  sideFromExposure,
  sourceMix,
} from './modelFormat'

function HourScoreCard({ hour }) {
  if (!hour) {
    return (
      <section className="mp-card" aria-labelledby="mp-note-title">
        <div className="mp-card-head"><h2 id="mp-note-title">La nota</h2></div>
        <p className="mp-note">Sin hora seleccionada.</p>
      </section>
    )
  }
  const ok = hour.score_status === 'ok'
  const side = sideFromExposure(hour.target_exposure)
  return (
    <section className="mp-card" aria-labelledby="mp-note-title">
      <div className="mp-card-head">
        <h2 id="mp-note-title">La nota</h2>
        {ok ? (
          <span className="mp-chip" style={{ color: scoreLabelColor(hour.label), borderColor: scoreLabelColor(hour.label) }}>
            {hour.label || 'sin etiqueta'}
          </span>
        ) : (
          <span className="mp-chip">Sin puntaje</span>
        )}
      </div>
      {ok ? (
        <>
          <div className="mp-score-line">
            <span className="mp-score-big" style={{ fontSize: 38 }}>{formatScoreValue(hour.score_percentile)}</span>
            <span className="mp-score-den">/ 100</span>
          </div>
          <GaugeLarge value={hour.score_percentile} label={hour.label} side={side} />
          <p className="mp-note">
            Percentil del puntaje contra los últimos 6 meses. Resume las tres estimaciones en una posición relativa,
            no en un monto esperado.
          </p>
          <p className="mp-note" style={{ marginTop: 6 }}>
            Lectura horaria de las {formatUtcDateTime(hour.hour_ts)}.
            {hour.decision_ts ? ` La última decisión (${formatUtcDateTime(hour.decision_ts)}) usó ${formatScoreValue(hour.decision_score_percentile)}.` : ''}
          </p>
          <p className="mp-tiny" style={{ marginTop: 6 }}>
            Zonas: 0–20 entrada corta · 80–100 entrada larga. Salidas según la posición: larga &lt; 40/50/60;
            corta &gt; 60/50/40 (100 − salida).
          </p>
        </>
      ) : (
        <div>
          <div className="mp-score-line"><span className="mp-score-big" style={{ fontSize: 38 }}>—</span></div>
          <p className="mp-note" style={{ marginTop: 6 }}><b>Sin puntaje</b></p>
          <p className="mp-note">Motivo: {scoreReason('not_available', hour)}.</p>
        </div>
      )}
    </section>
  )
}

function PositionStep({ hour }) {
  if (!hour) return null
  const side = sideFromExposure(hour.target_exposure)
  return (
    <section className="mp-card" aria-labelledby="mp-pos-step-title">
      <div className="mp-card-head">
        <h2 id="mp-pos-step-title">Posición</h2>
        <span className="mp-chip mp-chip-sim">Simulado</span>
      </div>
      <div className="mp-pos-big">
        <span style={{ color: hour.target_exposure < 0 ? 'var(--color-negative)' : hour.target_exposure > 0 ? 'var(--color-positive)' : 'var(--color-text)' }}>
          {formatExposurePct(hour.target_exposure)}
        </span>
        <small>del capital</small>
      </div>
      <div className="mp-pos-grid" style={{ marginTop: 8 }}>
        <div className="mp-kv"><span>Decisión · {formatUtcDateTime(hour.decision_ts)}</span><b>{decisionStatusLabel(hour.decision_status)}</b></div>
        <div className="mp-kv"><span>Antes</span><b>{formatExposurePct(hour.previous_exposure)}</b></div>
        <div className="mp-kv"><span>Ejecución</span><b>{formatUtcDateTime(hour.execution_ts)}</b></div>
      </div>
      <p className="mp-note" style={{ marginTop: 6 }}>
        <b>Sin stop fijo.</b> {gaugeSideText(side)} Posición simulada; no opera.
      </p>
      <div className="mp-links-row" style={{ marginTop: 10 }}>
        <Link className="mp-arrow-link" to="/modelo">Ver en vivo →</Link>
        <Link className="mp-arrow-link" to="/modelo?tab=operacion">Ver la operación →</Link>
      </div>
    </section>
  )
}

export default function ModelDecisionsTab({ state, hours, selectedIndex, onSelect, selectedHour }) {
  const first = hours[0]
  const last = hours[hours.length - 1]
  const stale = state.history?.stale || state.history?.data?.status === 'stale'
  const mix = sourceMix(hours)
  return (
    <div className="mp-tab">
      <div className="mp-page-head">
        <div>
          <p className="mp-eyebrow">Decisiones · cómo se arma</p>
          <h1>El recorrido del modelo</h1>
          <p>
            De lo que vio a la posición, en el orden en que lo piensa: qué vio → qué estima → nota → votos de las 12
            reglas → posición. Todo hasta {selectedHour?.hour_ts ? formatUtcDateTime(selectedHour.hour_ts) : 'la última hora disponible'}.
          </p>
        </div>
        <div className="mp-stamp">
          Lectura horaria: {selectedHour?.hour_ts ? formatUtcDateTime(selectedHour.hour_ts) : '—'}<br />
          Ventana de 168 h: {first && last ? `${formatUtcDateTime(first.hour_ts)} → ${formatUtcDateTime(last.hour_ts)}` : '—'}
        </div>
      </div>

      {stale && (
        <div className="mp-state-banner" role="status">
          <b>Datos atrasados:</b> lectura desactualizada (más de 2 h 30 min). Los valores marcados como desactualizados pueden haber cambiado.
        </div>
      )}

      <div className="mp-flow">
        <div className="mp-step mp-step-1"><InputsCard hours={hours} hour={selectedHour} mixedSources={mix.mixed} /></div>
        <div className="mp-step"><EstimateCard hour={selectedHour} /></div>
        <div className="mp-step"><HourScoreCard hour={selectedHour} /></div>
        <div className="mp-step mp-step-4"><DecisionVotesCard hour={selectedHour} /></div>
        <div className="mp-step mp-step-5"><PositionStep hour={selectedHour} /></div>
      </div>

      <section className="mp-card mp-selector-strip" data-testid="hour-selector-strip" style={{ marginTop: 12 }}>
        <div className="mp-card-head">
          <h2>Elegí la hora de la ventana</h2>
          <div className="mp-card-chips">
            <StatusBadge stale={state.history?.stale} error={state.history?.error} testId="stale-history" loading={!state.history?.loaded && !state.history?.data} hasData={Boolean(state.history?.data)} />
            <span className="mp-chip">Puntero o ← → · Inicio y Fin</span>
          </div>
        </div>
        <SelectedHourReadout hour={selectedHour} showSourceTag={mix.mixed} />
        <ModelHistoryChart
          hours={hours}
          selectedIndex={selectedIndex}
          onSelect={onSelect}
          showScore
          compact
          label="Selector de hora de la ventana de 7 días con precio y puntaje"
        />
        <p className="mp-tiny" style={{ marginTop: 6 }}>
          {mix.recalculated > 0
            ? `${mix.recalculated} de ${mix.total} horas recalculadas; la franja tenue las marca en el gráfico.`
            : 'Todas las horas de la ventana son en vivo.'}
          {' '}Las contribuciones, estimaciones y comparaciones de abajo usan siempre la hora seleccionada.
        </p>
      </section>

      <div style={{ marginTop: 12 }}>
        <ContributionsCard hour={selectedHour} mixedSources={mix.mixed} />
      </div>

      <p className="mp-note" style={{ marginTop: 10 }}>
        Cómo leerlo: las mediciones horarias alimentan 3 estimaciones (8/24/72 h) que se resumen en una nota 0–100
        comparada con los últimos 6 meses. Cada 4 h, 12 reglas (4 entradas × 3 salidas) votan largas, cortas o planas;
        el promedio de sus posiciones, escalado cuando BTC es volátil, es la posición (0–100 % del capital, sin
        apalancamiento). Sin stop fijo: la salida se decide por el puntaje en cada decisión (larga: puntaje &lt; 40/50/60;
        corta: puntaje &gt; 60/50/40 = 100 − salida).
      </p>
    </div>
  )
}

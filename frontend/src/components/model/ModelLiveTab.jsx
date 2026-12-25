import { Link } from 'react-router-dom'
import ModelHistoryChart from './ModelHistoryChart'
import SelectedHourReadout from './SelectedHourReadout'
import {
  ContributionsCard,
  EstimateCard,
  OpenPositionCard,
  ScoreCard,
  StatusBadge,
} from './ModelParts'
import { formatUtcDateTime, isNum, sourceMix } from './modelFormat'

export default function ModelLiveTab({ state, hours, selectedIndex, onSelect, selectedHour }) {
  const first = hours[0] || null
  const last = hours[hours.length - 1] || null
  const historyStatus = state.history?.data?.status
  const staleHistory = state.history?.stale || historyStatus === 'stale'
  const scoreData = state.score?.data
  const mix = sourceMix(hours)
  const latestHour = last?.hour_ts || scoreData?.hour_ts
  const windowLabel = first && last
    ? `${formatUtcDateTime(first.hour_ts)} → ${formatUtcDateTime(last.hour_ts)}`
    : 'sin ventana cargada'

  return (
    <div className="mp-tab">
      <div className="mp-page-head">
        <div>
          <p className="mp-eyebrow">En vivo · control del modelo</p>
          <h1>Qué piensa el modelo ahora</h1>
          <p>
            Puntaje, estimaciones y posición simulada del modelo <code>btc_multi_signal v1</code>.
            Todo lo que se ve es hasta {latestHour ? formatUtcDateTime(latestHour) : 'la última hora disponible'}; nada posterior.
          </p>
        </div>
        <div className="mp-stamp">
          Ventana de 7 días: {windowLabel}<br />
          BTCUSDT perpetual · 1x · sin apalancamiento
        </div>
      </div>

      {(staleHistory || state.history?.error) && (
        <div className="mp-state-banner" role="status">
          <b>Historial desactualizado:</b> {state.history?.error || 'la ventana de 7 días puede estar atrasada'}.
          Los valores marcados como desactualizados pueden haber cambiado.
        </div>
      )}
      {scoreData && scoreData.status !== 'ok' && (
        <div className="mp-state-banner" role="status">
          <b>Sin puntaje nuevo:</b> la última lectura no está disponible ({scoreData.status === 'not_available' ? 'datos insuficientes' : scoreData.status === 'stale' ? 'lectura desactualizada' : 'sin lectura'}). Se conserva la última posición conocida y el historial hasta {last?.hour_ts ? formatUtcDateTime(last.hour_ts) : '—'}.
        </div>
      )}

      <div className="mp-now-grid">
        <ScoreCard entry={state.score} />
        <EstimateCard hour={selectedHour} />
        <ContributionsCard hour={selectedHour} mixedSources={mix.mixed} />
      </div>

      <div className="mp-live-grid">
        <section className="mp-card" aria-labelledby="mp-week-title">
          <div className="mp-card-head">
            <h2 id="mp-week-title">Últimos 7 días</h2>
            <div className="mp-chart-legend" aria-hidden="true">
              <span><i className="mp-lg-line" style={{ color: 'var(--color-text)' }} />Precio</span>
              <span><i className="mp-lg-line" style={{ color: 'var(--color-tf-4h)' }} />Puntaje</span>
              <span><i className="mp-lg-bar" style={{ color: 'var(--color-negative)' }} />Posición corta</span>
              <span><i className="mp-lg-bar" style={{ color: 'var(--color-positive)' }} />Posición larga</span>
              <span><i className="mp-lg-dash" style={{ color: 'var(--color-warning)' }} />Umbrales 40/50/60</span>
              <span><i className="mp-lg-dash" style={{ color: 'var(--color-text-secondary)' }} />Ahora</span>
              {mix.recalculated > 0 && <span><i className="mp-lg-rec" />Recalculada</span>}
            </div>
          </div>
          <p className="mp-note" style={{ marginBottom: 8 }}>
            Precio, puntaje y posición comparten la misma línea de tiempo ({windowLabel}).
            Pasá el puntero o usá ← → con el teclado; Inicio y Fin van a los extremos.
          </p>
          <SelectedHourReadout hour={selectedHour} showSourceTag={mix.mixed} />
          <ModelHistoryChart
            hours={hours}
            selectedIndex={selectedIndex}
            onSelect={onSelect}
            showScore
            label="Gráfico de los últimos 7 días con precio, puntaje y posición"
          />
          <p className="mp-note" style={{ marginTop: 8 }}>
            Puntaje: 0–100 relativo a los últimos 6 meses. Zonas de entrada: corta 0–20 (reglas en 20/15/10/5),
            larga 80–100 (reglas en 80/85/90/95). Líneas amarillas: umbrales de salida 40, 50 y 60; una posición
            larga sale si el puntaje cae por debajo de 40/50/60 y una corta si sube por encima de 60/50/40 (100 − salida).
            Posición en % del capital: corto abajo, largo arriba.
            {mix.recalculated > 0 ? ` La franja tenue marca las ${mix.recalculated} horas recalculadas de la ventana.` : ''}
          </p>
        </section>

        <aside className="mp-live-aside">
          <OpenPositionCard tradesEntry={state.trades} scoreEntry={state.score} />
          <div className="mp-links-row">
            <Link className="mp-arrow-link" to="/modelo?tab=operacion">Ver la operación en detalle →</Link>
            <Link className="mp-arrow-link" to="/modelo?tab=decisiones">Ver el razonamiento →</Link>
          </div>
        </aside>
      </div>

      <p className="mp-note" style={{ marginTop: 12 }}>
        Cómo se arma: las mediciones horarias se agrupan en features → 3 estimaciones (8/24/72 h) → un puntaje 0–100
        comparado con los últimos 6 meses. Cada 4 h, 12 reglas votan (entrada larga 80/85/90/95, corta 20/15/10/5;
        salida 40/50/60); el promedio de sus posiciones, escalado cuando BTC es volátil, es la posición (0–100 % del
        capital, sin apalancamiento). Sin stop fijo: sale cuando el puntaje cruza los umbrales de salida según el lado.
      </p>
    </div>
  )
}

import {
  formatExposurePct,
  formatForecastPct,
  formatPriceValue,
  formatScoreValue,
  formatUtcDateTime,
  isNum,
} from './modelFormat'

export default function SelectedHourReadout({ hour, showSourceTag = true }) {
  if (!hour) {
    return (
      <div className="mp-readout" data-testid="selected-hour-readout">
        <span>Sin hora seleccionada</span>
      </div>
    )
  }
  const ok = hour.score_status === 'ok' && isNum(hour.score_percentile)
  const forecasts = hour.forecasts || {}
  const estimateText = [forecasts.h8, forecasts.h24, forecasts.h72].some((v) => isNum(v))
    ? `${formatForecastPct(forecasts.h8)} / ${formatForecastPct(forecasts.h24)} / ${formatForecastPct(forecasts.h72)}`
    : '— / — / —'
  return (
    <div className="mp-readout" data-testid="selected-hour-readout" aria-live="polite">
      <span className="mp-readout-time">{formatUtcDateTime(hour.hour_ts)}</span>
      <span>Precio <b>{formatPriceValue(hour.price_close)}</b> <span className="mp-unit">USD</span></span>
      <span>Puntaje <b>{ok ? formatScoreValue(hour.score_percentile) : '—'}</b><span className="mp-unit"> / 100</span></span>
      <span>Posición <b>{formatExposurePct(hour.target_exposure)}</b></span>
      <span>Estimación 8/24/72 h <b>{estimateText}</b></span>
      {showSourceTag && (
        hour.isRecalculated ? (
          <span className="mp-tag mp-tag-rec" title="Hora recalculada por el modelo">recalculada</span>
        ) : (
          <span className="mp-tag" title="Hora registrada en vivo">en vivo</span>
        )
      )}
    </div>
  )
}

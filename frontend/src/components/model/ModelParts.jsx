import { formatNumber, formatSigned } from '../../utils/format'
import {
  CONTRIBUTION_NAMES,
  classifyNormalInusual,
  decisionRows,
  decisionStatusLabel,
  exitOutcomeText,
  formatBtcDelta,
  formatExposurePct,
  formatForecastPct,
  formatPlainPct,
  formatPriceValue,
  formatRuleCounts,
  formatScoreValue,
  formatSignedPct,
  formatUtcDateTime,
  formatUtcHhMm,
  gaugeSideText,
  isNum,
  reasonLabel,
  scoreLabelColor,
  scoreReason,
  sideFromExposure,
  topContributions,
} from './modelFormat'

const MUTED = 'var(--color-text-muted)'
const TEXT_DIM = 'var(--color-text-secondary)'

export function StatusBadge({ stale, error, testId, loading = false, hasData = true }) {
  if (loading) return <span className="mp-chip">Cargando…</span>
  if (!stale && !error) return null
  const label = error && !(stale && hasData) ? 'Sin conexión' : 'Desactualizado'
  const message = error || 'Los datos mostrados pueden haber cambiado.'
  return (
    <span
      className="mp-status-badge"
      role="status"
      data-testid={testId}
      title={message}
    >
      {label}
    </span>
  )
}

export function Sparkline({ values, ariaLabel }) {
  const list = Array.isArray(values) ? values : []
  const finite = list.map((v, i) => ({ v, i })).filter((x) => isNum(x.v))
  if (finite.length < 2) return <span style={{ color: MUTED }}>—</span>
  const min = Math.min(...finite.map((x) => x.v))
  const max = Math.max(...finite.map((x) => x.v))
  const span = max - min || 1
  const w = 160
  const h = 34
  const n = list.length
  const points = []
  let started = false
  finite.forEach(({ v, i }) => {
    const x = n <= 1 ? 0 : (i / (n - 1)) * w
    const y = 3 + ((max - v) / span) * (h - 6)
    points.push({ x, y, started })
    started = true
  })
  const d = points.map((p, idx) => `${idx === 0 ? 'M' : 'L'}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ')
  const last = points[points.length - 1]
  return (
    <svg
      className="mp-spark"
      viewBox={`0 0 ${w} ${h}`}
      width="100%"
      height={h}
      role="img"
      aria-label={ariaLabel || 'Serie de la ventana'}
    >
      <path d={d} fill="none" stroke="var(--color-text-muted)" strokeWidth="1.4" strokeLinejoin="round" strokeLinecap="round" />
      <circle cx={last.x} cy={last.y} r="2.4" fill="var(--color-warning)" stroke="var(--color-panel)" strokeWidth="1" />
    </svg>
  )
}

export function GaugeLarge({ value, label, side = null }) {
  const pct = isNum(value) ? Math.max(0, Math.min(100, value)) : null
  const color = scoreLabelColor(label)
  const sideText = gaugeSideText(side)
  return (
    <div className="mp-gauge-wrap">
      <div
        className="mp-gauge"
        data-testid="score-gauge-large"
        role="img"
        aria-label={pct === null
          ? `Puntaje sin valor. ${sideText}`
          : `Puntaje ${formatScoreValue(pct)} de 100. Zonas de entrada corta de 0 a 20 y larga de 80 a 100; umbrales de salida 40, 50 y 60. ${sideText}`}
      >
        <div className="mp-gauge-zone mp-gauge-short" />
        <div className="mp-gauge-zone mp-gauge-long" />
        {[20, 80].map((m) => <span key={m} className="mp-gauge-tick" style={{ left: `${m}%` }} />)}
        {[40, 50, 60].map((m) => <span key={m} className="mp-gauge-exit" style={{ left: `${m}%` }} />)}
        {pct !== null && (
          <span className="mp-gauge-needle" style={{ left: `${pct}%`, backgroundColor: color }} />
        )}
      </div>
      <div className="mp-gauge-labels" aria-hidden="true">
        {[0, 20, 40, 50, 60, 80, 100].map((m) => (
          <span key={m} style={{ left: `${m}%` }}>{m}</span>
        ))}
      </div>
      <p className="mp-gauge-side" data-testid="gauge-side-line">{sideText}</p>
    </div>
  )
}

export function ScoreCard({ entry }) {
  const score = entry?.data
  const loading = !entry?.loaded && !score
  const unavailable = !score || score.status !== 'ok'
  return (
    <section className="mp-card mp-now-score" data-testid="score-card" aria-labelledby="mp-score-title">
      <div className="mp-card-head">
        <h2 id="mp-score-title">Puntaje del modelo</h2>
        <div className="mp-card-chips">
          <StatusBadge stale={entry?.stale} error={entry?.error} testId="stale-score" loading={loading} hasData={Boolean(score)} />
          {!unavailable && (
            <span className="mp-chip" style={{ color: scoreLabelColor(score.label), borderColor: scoreLabelColor(score.label) }}>
              {score.label || 'sin etiqueta'}
            </span>
          )}
        </div>
      </div>

      {loading ? (
        <p className="mp-note">Cargando puntaje…</p>
      ) : unavailable ? (
        <div>
          <div className="mp-score-line">
            <span className="mp-score-big">—</span>
            <span className="mp-score-den">sin valor</span>
          </div>
          <p className="mp-note" style={{ marginTop: 6 }}>
            <b>Sin puntaje</b> · {scoreReason(score?.status || 'error', score)}
          </p>
          <p className="mp-note" style={{ marginTop: 6 }}>
            No hay lectura nueva del modelo. Se conserva la última posición conocida y el historial de la ventana.
          </p>
        </div>
      ) : (
        <>
          <div className="mp-score-line">
            <span className="mp-score-big" data-testid="score-value">
              {formatScoreValue(score.score_percentile)}
            </span>
            <span className="mp-score-den">/ 100</span>
            <span className="mp-note">percentil contra los últimos 6 meses</span>
          </div>
          <GaugeLarge value={score.score_percentile} label={score.label} side={sideFromExposure(score.target_exposure)} />
          <p className="mp-posture">
            <span style={{ color: MUTED }}>Postura:</span>{' '}
            <b style={{ color: isNum(score.target_exposure) ? (score.target_exposure < 0 ? 'var(--color-negative)' : score.target_exposure > 0 ? 'var(--color-positive)' : 'var(--color-neutral)') : 'var(--color-text)' }}>
              {formatExposurePct(score.target_exposure)}
            </b>
            {score.rules && [score.rules.long, score.rules.short, score.rules.flat].some((v) => isNum(v)) && (
              <span style={{ color: MUTED }}>
                {' '}· {formatRuleCounts(score.rules)}
              </span>
            )}
          </p>
          <div className="mp-kv">
            <span>Última decisión · {formatUtcDateTime(score.decision_ts)}</span>
            <b>puntaje {formatScoreValue(score.decision_score_percentile)}</b>
          </div>
          <div className="mp-kv">
            <span>Próxima decisión</span>
            <b>{score.next_decision_ts ? `${formatUtcDateTime(score.next_decision_ts)}` : '—'}</b>
          </div>
          <p className="mp-note" style={{ marginTop: 6 }}>
            Puntaje horario de la última lectura generada el {formatUtcDateTime(score.generated_at)}.
            {isNum(score.score_percentile) && isNum(score.decision_score_percentile) && (
              <> La decisión de {formatUtcHhMm(score.decision_ts) || '—'} UTC usó {formatScoreValue(score.decision_score_percentile)}.</>
            )}
          </p>
        </>
      )}
    </section>
  )
}

function EstimateRow({ label, value, shape }) {
  const clamped = isNum(value) ? Math.max(-2, Math.min(2, value)) : null
  const left = clamped === null ? null : ((clamped + 2) / 4) * 100
  return (
    <div className="mp-est-row">
      <span className="mp-est-h">{label}</span>
      <div className="mp-est-track">
        <div className="mp-est-zero" />
        {left !== null && (
          <div
            className={`mp-est-mark mp-est-${shape}`}
            style={{ left: `${left}%` }}
            title={`${label}: ${formatForecastPct(value)} (eje −2 % a +2 %)`}
          />
        )}
      </div>
      <span className="mp-est-v">{formatForecastPct(value)}</span>
    </div>
  )
}

export function EstimateCard({ hour }) {
  const forecasts = hour?.forecasts
  const hasValue = forecasts && [forecasts.h8, forecasts.h24, forecasts.h72].some((v) => isNum(v))
  const available = hour && hour.score_status === 'ok' && hasValue
  return (
    <section className="mp-card" data-testid="estimate-card" aria-labelledby="mp-est-title">
      <div className="mp-card-head">
        <h2 id="mp-est-title">Qué espera</h2>
        <span className="mp-chip mp-chip-est">estimación, no promesa</span>
      </div>
      {!available ? (
        <p className="mp-note">
          {hour ? 'Sin estimación para esta hora' : 'Sin hora seleccionada'}.
          {hour?.score_status !== 'ok' && hour?.reason?.length > 0 ? ` Motivo: ${hour.reason.map(reasonLabel).join(' · ')}.` : ''}
        </p>
      ) : (
        <>
          <p className="mp-note">
            Variación esperada del precio a 8, 24 y 72 h para la hora seleccionada
            {hour?.hour_ts ? ` (${formatUtcDateTime(hour.hour_ts)}).` : '.'}
          </p>
          <div className="mp-est-list">
            <EstimateRow label="8 h" value={forecasts.h8} shape="circle" />
            <EstimateRow label="24 h" value={forecasts.h24} shape="diamond" />
            <EstimateRow label="72 h" value={forecasts.h72} shape="square" />
            <div className="mp-est-row" aria-hidden="true">
              <span />
              <div className="mp-est-axis"><span>−2 %</span><span>0</span><span>+2 %</span></div>
              <span />
            </div>
          </div>
          <p className="mp-est-note">
            Son proyecciones del modelo, distintas del historial observado. El eje común va de −2 % a +2 % y no se amplía para no exagerar.
          </p>
        </>
      )}
    </section>
  )
}

export function ContributionsCard({ hour, mixedSources = false }) {
  const contributions = hour?.contributions_ridge
  const rows = contributions && typeof contributions === 'object'
    ? Object.entries(contributions).filter(([, v]) => isNum(v))
    : []
  rows.sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))
  const maxAbs = rows.length ? Math.max(...rows.map(([, v]) => Math.abs(v))) : 0
  return (
    <section className="mp-card" data-testid="contributions-card" aria-labelledby="mp-push-title">
      <div className="mp-card-head">
        <h2 id="mp-push-title">Qué empuja</h2>
        <span className="mp-chip">
          {hour?.hour_ts ? formatUtcDateTime(hour.hour_ts) : 'sin hora'}
          {mixedSources ? ` · ${hour?.isRecalculated ? 'recalculada' : 'en vivo'}` : ''}
        </span>
      </div>
      {rows.length === 0 ? (
        <p className="mp-note">
          {hour ? 'Sin contribuciones para esta hora.' : 'Sin hora seleccionada.'}
        </p>
      ) : (
        <>
          <p className="mp-note">
            Contribuciones por grupo de la hora seleccionada ({hour?.hour_ts ? formatUtcDateTime(hour.hour_ts) : '—'}),
            en unidades del puntaje combinado.
          </p>
          <div className="mp-contrib-list">
            {rows.map(([key, value], idx) => {
              const width = maxAbs > 0 ? Math.max(2, (Math.abs(value) / maxAbs) * 45) : 0
              const barStyle = value >= 0
                ? { left: '50%', width: `${width}%` }
                : { right: '50%', width: `${width}%` }
              return (
                <div key={key} className={`mp-contrib-row${idx < 2 ? ' mp-top' : ''}`}>
                  <span className="mp-contrib-name">
                    {value >= 0 ? '▲' : '▼'} {CONTRIBUTION_NAMES[key] || key}
                  </span>
                  <div className="mp-contrib-track">
                    <div className="mp-contrib-zero" aria-hidden="true" />
                    <div
                      className={`mp-contrib-bar ${value >= 0 ? 'mp-pos' : 'mp-neg'}`}
                      style={barStyle}
                    />
                  </div>
                  <span className={`mp-contrib-value ${value >= 0 ? 'mp-positive' : 'mp-negative'}`}>
                    {formatSigned(value, 2)}
                  </span>
                </div>
              )
            })}
          </div>
          <p className="mp-tiny" style={{ marginTop: 8 }}>
            Principales: {topContributions(contributions, 2)}. ▲ suma al puntaje; ▼ resta.
            Contribución de la hora seleccionada, no de la última lectura si elegiste otra hora.
          </p>
        </>
      )}
    </section>
  )
}

function inputRange(hour) {
  if (!hour || !isNum(hour.price_close) || !isNum(hour.price_high) || !isNum(hour.price_low) || hour.price_close === 0) return null
  return ((hour.price_high - hour.price_low) / hour.price_close) * 100
}

function InputField({ label, value, display, series, count }) {
  const info = classifyNormalInusual(series, value)
  const title = info.label === 'Sin referencia'
    ? `Sin referencia: ${info.count} horas con dato en la ventana de 168 h (mínimo 24).`
    : `${info.label}: percentil ${formatNumber(info.percentile, 1)} % contra las ${info.count} horas con dato de la ventana de 168 h. Lectura descriptiva, no el criterio del modelo.`
  return (
    <div className="mp-input-row">
      <div className="mp-input-head">
        <span>{label}</span>
        <span className={`mp-input-status ${info.label === 'Inusual' ? 'mp-unusual' : info.label === 'Normal' ? 'mp-normal' : 'mp-noref'}`} title={title}>
          {info.label}
        </span>
      </div>
      <div className="mp-input-value-row">
        <b>{display}</b>
        <span className="mp-input-compare" title={title}>
          {info.label === 'Sin referencia'
            ? `${info.count} h · sin referencia`
            : `percentil ${formatNumber(info.percentile, 1)} % · contra ${info.count} h`}
        </span>
      </div>
      <Sparkline values={series} ariaLabel={`Serie de ${label} en la ventana de ${count} h`} />
    </div>
  )
}

export function InputsCard({ hours, hour, mixedSources = false }) {
  const list = Array.isArray(hours) ? hours : []
  const inputs = hour?.inputs || {}
  const priceRange = inputRange(hour)
  const rangeSeries = list.map(inputRange)
  return (
    <section className="mp-card" data-testid="inputs-card" aria-labelledby="mp-inputs-title">
      <div className="mp-card-head">
        <h2 id="mp-inputs-title">Qué vio</h2>
        <span className="mp-chip">
          {hour?.hour_ts ? formatUtcDateTime(hour.hour_ts) : 'sin hora'}
          {mixedSources ? ` · ${hour?.isRecalculated ? 'recalculada' : 'en vivo'}` : ''}
        </span>
      </div>
      <p className="mp-note" style={{ marginBottom: 8 }}>
        Mediciones horarias de la hora seleccionada en 4 grupos. Los estados Normal / Inusual comparan cada valor
        contra las {list.length} horas con dato disponibles de la ventana de 168 h (percentil ≤ 5 o ≥ 95 = inusual).
        Es una lectura descriptiva, no el criterio del modelo (que compara contra 6 meses).
      </p>
      <div className="mp-groups">
        <div className="mp-group">
          <h3>Delta y footprint</h3>
          <InputField label="grande" value={inputs.large_trade_delta_btc} display={formatBtcDelta(inputs.large_trade_delta_btc)} series={list.map((h) => h.inputs.large_trade_delta_btc)} count={list.length} />
          <InputField label="chico" value={inputs.small_trade_delta_btc} display={formatBtcDelta(inputs.small_trade_delta_btc)} series={list.map((h) => h.inputs.small_trade_delta_btc)} count={list.length} />
          <InputField label="Ratio delta 24 h" value={inputs.delta_ratio_24h} display={isNum(inputs.delta_ratio_24h) ? formatSigned(inputs.delta_ratio_24h, 5) : '—'} series={list.map((h) => h.inputs.delta_ratio_24h)} count={list.length} />
        </div>
        <div className="mp-group">
          <h3>DOM</h3>
          <InputField label="Imbalance 2 %" value={inputs.dom_imbalance_2pct} display={isNum(inputs.dom_imbalance_2pct) ? formatSignedPct(inputs.dom_imbalance_2pct * 100, 2) : '—'} series={list.map((h) => h.inputs.dom_imbalance_2pct)} count={list.length} />
          <InputField label="Imbalance 1 %" value={inputs.dom_imbalance_1pct} display={isNum(inputs.dom_imbalance_1pct) ? formatSignedPct(inputs.dom_imbalance_1pct * 100, 2) : '—'} series={list.map((h) => h.inputs.dom_imbalance_1pct)} count={list.length} />
        </div>
        <div className="mp-group">
          <h3>Interés abierto, ratios y funding</h3>
          <InputField label="Interés abierto" value={inputs.open_interest} display={isNum(inputs.open_interest) ? formatNumber(inputs.open_interest, 0) : '—'} series={list.map((h) => h.inputs.open_interest)} count={list.length} />
          <InputField label="Funding" value={inputs.funding_bps} display={isNum(inputs.funding_bps) ? `${formatSigned(inputs.funding_bps, 2)} bps` : '—'} series={list.map((h) => h.inputs.funding_bps)} count={list.length} />
          <InputField label="Ratio top traders" value={inputs.top_trader_ratio} display={isNum(inputs.top_trader_ratio) ? formatNumber(inputs.top_trader_ratio, 3) : '—'} series={list.map((h) => h.inputs.top_trader_ratio)} count={list.length} />
          <InputField label="Ratio global" value={inputs.global_ratio} display={isNum(inputs.global_ratio) ? formatNumber(inputs.global_ratio, 3) : '—'} series={list.map((h) => h.inputs.global_ratio)} count={list.length} />
        </div>
        <div className="mp-group">
          <h3>Precio y volatilidad</h3>
          <InputField label="Precio" value={hour?.price_close} display={formatPriceValue(hour?.price_close)} series={list.map((h) => h.price_close)} count={list.length} />
          <InputField label="Rango horario" value={priceRange} display={isNum(priceRange) ? formatSignedPct(priceRange, 2) : '—'} series={rangeSeries} count={list.length} />
          <InputField label="VPOC previo" value={inputs.prior_day_vpoc} display={formatPriceValue(inputs.prior_day_vpoc)} series={list.map((h) => h.inputs.prior_day_vpoc)} count={list.length} />
          <InputField label="Distancia VPOC previo" value={inputs.prior_day_vpoc_distance_pct} display={isNum(inputs.prior_day_vpoc_distance_pct) ? formatPlainPct(inputs.prior_day_vpoc_distance_pct, 2) : '—'} series={list.map((h) => h.inputs.prior_day_vpoc_distance_pct)} count={list.length} />
        </div>
      </div>
    </section>
  )
}

export function DecisionVotesCard({ hour }) {
  const rules = hour?.rules
  const hasRules = rules && [rules.long, rules.short, rules.flat].some((v) => isNum(v))
  return (
    <section className="mp-card" aria-labelledby="mp-votes-title">
      <div className="mp-card-head">
        <h2 id="mp-votes-title">Votos de las 12 reglas</h2>
        <span className="mp-chip">{hour?.decision_ts ? formatUtcDateTime(hour.decision_ts) : 'sin decisión'}</span>
      </div>
      {!hasRules ? (
        <p className="mp-note">Sin votos disponibles para esta hora.</p>
      ) : (
        <>
          <div className="mp-vote-bars">
            {[
              ['Largas', rules.long, 'var(--color-positive)'],
              ['Cortas', rules.short, 'var(--color-negative)'],
              ['Planas', rules.flat, 'var(--color-neutral)'],
            ].map(([label, count, color]) => (
              <div key={label} className="mp-vote-row">
                <span>{label}</span>
                <div className="mp-vote-track">
                  <div className="mp-vote-fill" style={{ width: `${isNum(count) ? Math.min(100, (count / 12) * 100) : 0}%`, backgroundColor: color }} />
                </div>
                <b>{isNum(count) ? formatNumber(count, 0) : '—'}</b>
              </div>
            ))}
          </div>
          <p className="mp-summary">
            {formatRuleCounts(rules)}
            {' → '}posición <b>{formatExposurePct(hour.target_exposure)}</b>
            {hour.previous_exposure != null ? ` (antes ${formatExposurePct(hour.previous_exposure)})` : ''}.
          </p>
          <p className="mp-note" style={{ marginTop: 5 }}>
            La API entrega el conteo de las 12 reglas (4 entradas × 3 salidas), no el voto individual de cada regla.
            Decisión: {decisionStatusLabel(hour.decision_status)}{hour.execution_ts ? ` · ejecución ${formatUtcDateTime(hour.execution_ts)}` : ''}.
            Reglas: entrada larga ≥ 80/85/90/95, entrada corta ≤ 20/15/10/5; salida 40/50/60. Sin stop fijo.
          </p>
          <p className="mp-note" style={{ marginTop: 5 }}>
            Salida normalizada por lado: una regla larga con salida X sale si el puntaje cae por debajo de X;
            una corta sale si el puntaje supera 100 − salida (100 − X).
          </p>
          {sideFromExposure(hour.target_exposure) && (
            <p className="mp-note" style={{ marginTop: 5 }}>
              {exitOutcomeText(sideFromExposure(hour.target_exposure), hour.decision_score_percentile)}
            </p>
          )}
        </>
      )}
    </section>
  )
}

function FlagBadges({ trade }) {
  const provisional = trade.entry_provisional || trade.average_entry_provisional || (trade.additions || []).some((a) => a.provisional)
  return (
    <div className="mp-flags">
      {trade.pending_execution_price && <span className="mp-flag mp-flag-warn">Precio pendiente</span>}
      {provisional && <span className="mp-flag mp-flag-warn">Provisional</span>}
      {trade.funding_complete === false && <span className="mp-flag mp-flag-warn">Funding incompleto</span>}
      {trade.entry_pre_window && <span className="mp-flag">Venía de antes de la ventana</span>}
    </div>
  )
}

export function OpenPositionCard({ tradesEntry, scoreEntry, detailed = false }) {
  const data = tradesEntry?.data
  const openTrade = data?.open?.[0] || null
  const loading = !tradesEntry?.loaded && !data
  const flags = openTrade ? <FlagBadges trade={openTrade} /> : null
  const resultKnown = openTrade && isNum(openTrade.unrealized_percent_of_capital)
  return (
    <section className="mp-card" data-testid="open-position-card" aria-labelledby="mp-open-title">
      <div className="mp-card-head">
        <h2 id="mp-open-title">{detailed ? 'Operación abierta' : 'Operación abierta'}</h2>
        <div className="mp-card-chips">
          <StatusBadge stale={tradesEntry?.stale || data?.status === 'stale'} error={tradesEntry?.error} testId="stale-trades" loading={loading} hasData={Boolean(data)} />
          <span className="mp-chip mp-chip-sim">Simulado</span>
        </div>
      </div>
      {loading ? (
        <p className="mp-note">Cargando operación…</p>
      ) : !data || data.status === 'not_available' && data.open.length === 0 ? (
        <div>
          <p className="mp-note"><b>Sin operación abierta</b></p>
          {data?.reason && <p className="mp-note" style={{ marginTop: 5 }}>Motivo: {reasonLabel(data.reason)}.</p>}
          {scoreEntry?.data?.next_decision_ts && (
            <p className="mp-note" style={{ marginTop: 5 }}>Próxima decisión: {formatUtcDateTime(scoreEntry.data.next_decision_ts)}.</p>
          )}
        </div>
      ) : !openTrade ? (
        <div>
          <div className="mp-pos-big">Sin operación</div>
          <p className="mp-note" style={{ marginTop: 5 }}>0 % del capital · el modelo está fuera del mercado.</p>
          {scoreEntry?.data?.next_decision_ts && (
            <p className="mp-note" style={{ marginTop: 5 }}>Próxima decisión: {formatUtcDateTime(scoreEntry.data.next_decision_ts)}.</p>
          )}
        </div>
      ) : (
        <>
          <div className="mp-pos-big">
            <span style={{ color: openTrade.side === 'short' ? 'var(--color-negative)' : openTrade.side === 'long' ? 'var(--color-positive)' : 'var(--color-text)' }}>
              {formatExposurePct(openTrade.exposure)}
            </span>
            <small>del capital · sin apalancamiento</small>
          </div>
          {flags}
          <div className="mp-pos-grid">
            <div className="mp-kv">
              <span>Entrada{openTrade.entry_ts ? ` · ${formatUtcDateTime(openTrade.entry_ts)}` : ''}</span>
              <b>{formatPriceValue(openTrade.entry_price)}</b>
            </div>
            <div className="mp-kv">
              <span>Precio promedio</span>
              <b>{formatPriceValue(openTrade.average_entry)}{openTrade.average_entry_provisional ? ' · provisional' : ''}</b>
            </div>
            {openTrade.additions?.length > 0 && (
              <div className="mp-kv">
                <span>Ampliaciones</span>
                <b>{openTrade.additions.length}</b>
              </div>
            )}
            <div className="mp-kv">
              <span>Precio actual{data.current_price_hour_ts ? ` · ${formatUtcDateTime(data.current_price_hour_ts)}` : ''}</span>
              <b>{formatPriceValue(data.current_price)}</b>
            </div>
            <div className="mp-kv">
              <span>Exposición actual</span>
              <b>{isNum(openTrade.exposure) ? `${formatNumber(Math.abs(openTrade.exposure) * 100, 1)} % del capital` : '—'}</b>
            </div>
          </div>
          <div className="mp-divider" />
          <p className="mp-tiny">Ganancia abierta (simulada, derivada de los datos; neta de costos y funding conocidos)</p>
          <div className={`mp-pnl-big ${resultKnown ? (openTrade.unrealized_percent_of_capital >= 0 ? 'mp-positive' : 'mp-negative') : ''}`}>
            {resultKnown ? formatSignedPct(openTrade.unrealized_percent_of_capital, 2) : reasonLabel(openTrade.reason || 'no_price_available')}
            {resultKnown && <small> del capital</small>}
          </div>
          {resultKnown && (
            <p className="mp-note">
              Bruto {formatSignedPct(openTrade.gross_percent, 2)} · costos {isNum(openTrade.costs_percent) ? formatSignedPct(-Math.abs(openTrade.costs_percent), 2) : '—'} · funding {isNum(openTrade.funding_percent) ? formatSignedPct(openTrade.funding_percent, 2) : '—'}
              {openTrade.funding_complete === false ? ' (funding incompleto)' : ''}.
            </p>
          )}
          {detailed && openTrade.additions?.length > 0 && (
            <div className="mp-additions">
              <p className="mp-tiny">Ampliaciones de la operación</p>
              {openTrade.additions.map((add, idx) => (
                <div key={idx} className="mp-kv">
                  <span>{formatUtcDateTime(add.ts)}{add.provisional ? ' · provisional' : ''}</span>
                  <b>{add.provisional || !isNum(add.price) ? 'precio pendiente' : formatPriceValue(add.price)} · {isNum(add.added) ? `${formatNumber(add.added * 100, 1)} % del capital` : '—'}</b>
                </div>
              ))}
            </div>
          )}
          <p className="mp-note" style={{ marginTop: 6 }}>
            Sin stop fijo. {gaugeSideText(sideFromExposure(openTrade.exposure))} Todo es simulado; no opera.
          </p>
        </>
      )}
    </section>
  )
}

export function DecisionsTable({ hours }) {
  const rows = decisionRows(hours)
  return (
    <div className="mp-table-scroll" role="region" aria-label="Registro de decisiones cada 4 horas" tabIndex={0}>
      <table className="mp-decisions">
        <thead>
          <tr>
            <th scope="col">Fecha y hora UTC</th>
            <th scope="col" className="mp-num">Puntaje</th>
            <th scope="col" className="mp-num">Precio</th>
            <th scope="col" className="mp-num">Posición</th>
            <th scope="col">Reglas</th>
            <th scope="col">Cambio</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr><td colSpan={6}>Sin decisiones cargadas en la ventana.</td></tr>
          ) : rows.map((row, index) => {
            const older = rows[index + 1]
            const target = row.target_exposure
            const prev = older ? older.target_exposure : row.previous_exposure
            let change = '—'
            if (isNum(target) && isNum(prev)) {
              if (Math.abs(target - prev) < 1e-12) change = 'mantiene'
              else if (Math.abs(target) < 1e-12) change = 'cierra'
              else if (Math.abs(prev) < 1e-12) change = target > 0 ? 'abre largo' : 'abre corto'
              else if ((target > 0) !== (prev > 0)) change = target > 0 ? 'invierte a largo' : 'invierte a corto'
              else if (Math.abs(target) > Math.abs(prev)) change = 'amplía'
              else change = 'reduce'
            }
            const rules = row.rules
            return (
              <tr key={row.decision_ts}>
                <td className="mp-mono">{formatUtcDateTime(row.decision_ts)}</td>
                <td className="mp-num">{formatScoreValue(row.decision_score_percentile)}</td>
                <td className="mp-num">
                  <span>{formatPriceValue(row.price)}</span>
                  <span
                    className="mp-price-source"
                    title={row.priceSource === 'execution'
                      ? 'Precio de ejecución (5 minutos después de la decisión)'
                      : 'Sin precio de ejecución disponible; precio de la hora'}
                  >
                    {row.priceSource === 'execution' ? 'ejecución' : 'precio de la hora'}
                  </span>
                </td>
                <td className="mp-num">{formatExposurePct(target)}</td>
                <td>{formatRuleCounts(rules)}</td>
                <td>{change}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

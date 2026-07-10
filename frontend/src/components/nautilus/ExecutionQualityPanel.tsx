import type { ReactNode } from 'react'
import InfoTooltip from '../InfoTooltip'
import type { Metrics } from './nautilusApi'
import { formatNumber } from '../../utils/formatNumber'

interface ExecutionQualityPanelProps {
  metrics: Metrics | undefined | null
}

function Heading({ title, help }: { title: string; help: ReactNode }) {
  return (
    <div
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 6,
        marginTop: 12,
        marginBottom: 5,
        paddingBottom: 3,
        borderBottom: '1px solid var(--color-border)',
        color: 'var(--color-text-secondary)',
        fontSize: 11,
        letterSpacing: '0.06em',
      }}
    >
      <span>{title}</span>
      <InfoTooltip content={help} />
    </div>
  )
}

function Row({ label, value, tone }: { label: string; value: ReactNode; tone?: string }) {
  return (
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, padding: '2px 0', fontSize: 11 }}>
      <span style={{ color: 'var(--color-text-muted)' }}>{label}</span>
      <span style={{ color: tone || 'var(--color-text)', textAlign: 'right' }}>{value}</span>
    </div>
  )
}

function Note({ children }: { children: ReactNode }) {
  return (
    <div style={{ color: 'var(--color-text-muted)', fontSize: 10, lineHeight: 1.4, marginTop: 3 }}>
      {children}
    </div>
  )
}

/** Adverse slippage is a cost: positive bps is worse for the trade. */
function slipTone(bps: number | undefined): string {
  if (bps == null || bps <= 0) return 'var(--color-text)'
  return bps > 5 ? 'var(--color-negative)' : 'var(--color-warning)'
}

function bps(v: number | undefined): string {
  if (v == null) return '—'
  const sign = v > 0 ? '+' : ''
  return `${sign}${formatNumber(v, 2)} bps`
}

export default function ExecutionQualityPanel({ metrics }: ExecutionQualityPanelProps) {
  const m = metrics || {}
  const eq = m.execution_quality
  const lat = m.latency_model_ms
  const sbt = m.same_bar_sl_tp
  const plan = m.actor_plan

  const hasSlippage = Boolean(eq && (eq.trades_with_slippage || 0) > 0)
  const hasPartial = Boolean(eq && eq.partial_exit_rate_pct != null)
  const showExecQuality = hasSlippage || hasPartial

  const hasFill = Boolean(m.exit_model || lat != null || (sbt && sbt.exit_check_bars) || m.same_bar_reentries != null)

  const showCoverage = m.days_requested != null
  const daysMissing = m.days_missing || []

  const showActor = Boolean(plan)

  if (!showExecQuality && !hasFill && !showCoverage && !showActor) return null

  const latBase = lat?.base ?? 0
  const exitModel = m.exit_model

  return (
    <div style={{ fontFamily: 'var(--font-mono)' }}>
      {showExecQuality && (
        <>
          <Heading
            title="CALIDAD DE EJECUCIÓN"
            help={
              <>
                Cuánto peores fueron tus fills respecto del precio al que disparó la señal. En un
                replay fresco esto es el slippage que realmente habrías pagado cruzando el spread; una
                estrategia cuyo edge es más fino que su slippage no tiene edge en absoluto.
              </>
            }
          />
          {hasSlippage && (
            <>
              <Row label="Slip adverso — entrada" value={bps(eq?.avg_entry_slippage_bps)} tone={slipTone(eq?.avg_entry_slippage_bps)} />
              <Row label="Slip adverso — salida" value={bps(eq?.avg_exit_slippage_bps)} tone={slipTone(eq?.avg_exit_slippage_bps)} />
              <Row label="Slip adverso — ida y vuelta" value={bps(eq?.avg_roundtrip_slippage_bps)} tone={slipTone(eq?.avg_roundtrip_slippage_bps)} />
              <Row label="Peor entrada / salida" value={`${bps(eq?.worst_entry_slippage_bps)} / ${bps(eq?.worst_exit_slippage_bps)}`} tone={slipTone(Math.max(eq?.worst_entry_slippage_bps ?? 0, eq?.worst_exit_slippage_bps ?? 0))} />
            </>
          )}
          {hasPartial && (
            <Row label="Tasa de salida parcial" value={`${formatNumber(eq?.partial_exit_rate_pct, 1)}%`} />
          )}
          <Note>Un valor positivo en bps significa que el fill fue peor que el precio pretendido. Medido sobre los trades que llevan un precio de decisión.</Note>
        </>
      )}

      {hasFill && (
        <>
          <Heading
            title="REALISMO DE FILLS"
            help={
              <>
                Los supuestos horneados en cómo se llenaron las órdenes. Son las perillas con más
                chance de hacer que un backtest se vea mejor que el live: un modelo de exit optimista,
                latencia cero, y la ambigüedad intrabar que el motor tuvo que resolver de una forma u otra.
              </>
            }
          />
          {exitModel && (
            <>
              <Row
                label="Modelo de exit"
                value={exitModel === 'native_bracket' ? 'bracket nativo' : exitModel === 'bar_close_heuristic' ? 'heurística de cierre de vela' : exitModel}
                tone={exitModel === 'native_bracket' ? 'var(--color-positive)' : 'var(--color-warning)'}
              />
              <Note>
                {exitModel === 'native_bracket'
                  ? 'SL/TP enviados como órdenes reduce-only reales y llenados intrabar en el orden real de los ticks.'
                  : exitModel === 'bar_close_heuristic'
                    ? 'SL/TP resueltos al cierre de vela de 5 minutos recorriendo mínimo → máximo → cierre — la aproximación previa a ADR-0009, y lo que el live todavía corre.'
                    : 'Modelo de exit desconocido.'}
              </Note>
            </>
          )}
          {lat != null && (
            <>
              <Row
                label="Modelo de latencia"
                value={`${formatNumber(latBase, 0)} ms`}
                tone={latBase === 0 ? 'var(--color-warning)' : 'var(--color-text)'}
              />
              <Note>
                {latBase === 0
                  ? 'Baseline de latencia cero — un supuesto optimista que ninguna cuenta real tiene. Volvé a correr un finalista a 30–80 ms para ver cuánto edge sobrevive.'
                  : 'Latencia de ida y vuelta modelada contra el stream de ticks.'}
              </Note>
            </>
          )}
          {sbt && (sbt.exit_check_bars || 0) > 0 && (
            <>
              <Row
                label="SL + TP en la misma vela"
                value={`${sbt.ambiguous_bars ?? 0}/${sbt.exit_check_bars ?? 0} (${formatNumber(sbt.ambiguous_pct, 1)}%)`}
                tone={(sbt.ambiguous_pct ?? 0) > 20 ? 'var(--color-warning)' : 'var(--color-text)'}
              />
              <Note>Proporción de trades donde el SL y el TP se tocaron ambos dentro de una vela — la ambigüedad intrabar que el motor tuvo que romper. Cuanto más alta, más depende el PnL del orden de los ticks que de la estrategia.</Note>
            </>
          )}
          {m.same_bar_reentries != null && (
            <>
              <Row label="Reentradas en la misma vela" value={formatNumber(m.same_bar_reentries, 0)} tone={(m.same_bar_reentries || 0) > 0 ? 'var(--color-warning)' : 'var(--color-text)'} />
              <Note>Entradas abiertas en la misma vela en que una posición recién se cerró. El backtest reabre de forma síncrona; el live espera el cierre asíncrono, así que un conteo positivo es un gap de cantidad de trades entre backtest y live.</Note>
            </>
          )}
        </>
      )}

      {showCoverage && (
        <>
          <Heading
            title="COBERTURA DE DATOS"
            help={
              <>
                Si cada día que pediste realmente tenía aggTrades en disco. Un backtest sobre un
                rango con huecos probó en silencio menos días de los que creés, y cualquier día
                faltante alcanza para limitar el resultado a EXPERIMENTAL.
              </>
            }
          />
          <Row
            label="Días cubiertos"
            value={`${m.days_covered ?? '?'} / ${m.days_requested ?? '?'}`}
            tone={daysMissing.length > 0 ? 'var(--color-warning)' : 'var(--color-positive)'}
          />
          {daysMissing.length > 0 && (
            <div
              style={{
                marginTop: 5,
                padding: '5px 8px',
                borderRadius: 4,
                border: '1px solid var(--color-warning)',
                color: 'var(--color-warning)',
                fontSize: 10,
                lineHeight: 1.5,
              }}
            >
              {daysMissing.length} día{daysMissing.length === 1 ? '' : 's'} faltante{daysMissing.length === 1 ? '' : 's'}: {daysMissing.join(', ')}
            </div>
          )}
        </>
      )}

      {showActor && plan && (
        <>
          <Heading
            title="PLAN DE ACTORES"
            help={
              <>
                Qué actores de indicadores cargó el motor para esta estrategia, y si ese plan es
                promovible. Un plan construido sobre actores de profundidad de tier SCREENING, o uno
                que salteó un indicador sin actor de Nautilus, no puede producir un resultado promovible.
              </>
            }
          />
          {plan.plan?.actors && (
            <Row label="Actores" value={formatNumber(plan.plan.actors.length, 0)} />
          )}
          {plan.is_promotable != null && (
            <Row
              label="Promovible"
              value={plan.is_promotable ? 'sí' : 'no'}
              tone={plan.is_promotable ? 'var(--color-positive)' : 'var(--color-warning)'}
            />
          )}
          {(plan.advisory_unsupported_indicators?.length || 0) > 0 && (
            <div
              style={{
                marginTop: 5,
                padding: '5px 8px',
                borderRadius: 4,
                border: '1px solid var(--color-warning)',
                color: 'var(--color-warning)',
                fontSize: 10,
                lineHeight: 1.5,
              }}
            >
              {plan.advisory_unsupported_indicators?.length} indicador
              {(plan.advisory_unsupported_indicators?.length || 0) === 1 ? '' : 'es'} no soportado
              {(plan.advisory_unsupported_indicators?.length || 0) === 1 ? '' : 's'}: {plan.advisory_unsupported_indicators?.join(', ')}
            </div>
          )}
          {plan.warning && <Note>{plan.warning}</Note>}
        </>
      )}
    </div>
  )
}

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
            title="EXECUTION QUALITY"
            help={
              <>
                How much worse your fills were than the price the signal fired at. In a fresh
                replay this is the slippage you would actually have paid crossing the spread; a
                strategy whose edge is thinner than its slippage has no edge at all.
              </>
            }
          />
          {hasSlippage && (
            <>
              <Row label="Adverse slip — entry" value={bps(eq?.avg_entry_slippage_bps)} tone={slipTone(eq?.avg_entry_slippage_bps)} />
              <Row label="Adverse slip — exit" value={bps(eq?.avg_exit_slippage_bps)} tone={slipTone(eq?.avg_exit_slippage_bps)} />
              <Row label="Adverse slip — roundtrip" value={bps(eq?.avg_roundtrip_slippage_bps)} tone={slipTone(eq?.avg_roundtrip_slippage_bps)} />
              <Row label="Worst entry / exit" value={`${bps(eq?.worst_entry_slippage_bps)} / ${bps(eq?.worst_exit_slippage_bps)}`} tone={slipTone(Math.max(eq?.worst_entry_slippage_bps ?? 0, eq?.worst_exit_slippage_bps ?? 0))} />
            </>
          )}
          {hasPartial && (
            <Row label="Partial exit rate" value={`${formatNumber(eq?.partial_exit_rate_pct, 1)}%`} />
          )}
          <Note>Positive bps means the fill was worse than the intended price. Measured over trades that carry a decision price.</Note>
        </>
      )}

      {hasFill && (
        <>
          <Heading
            title="FILL REALISM"
            help={
              <>
                The assumptions baked into how orders filled. These are the knobs most likely to
                make a backtest look better than live: an optimistic exit model, zero latency, and
                intrabar ambiguity that the engine had to resolve one way or another.
              </>
            }
          />
          {exitModel && (
            <>
              <Row
                label="Exit model"
                value={exitModel === 'native_bracket' ? 'native bracket' : exitModel === 'bar_close_heuristic' ? 'bar-close heuristic' : exitModel}
                tone={exitModel === 'native_bracket' ? 'var(--color-positive)' : 'var(--color-warning)'}
              />
              <Note>
                {exitModel === 'native_bracket'
                  ? 'SL/TP submitted as real reduce-only orders and filled intrabar in true tick order.'
                  : exitModel === 'bar_close_heuristic'
                    ? 'SL/TP resolved at 5-minute bar close by walking low → high → close — the pre-ADR-0009 approximation, and what live still runs.'
                    : 'Unknown exit model.'}
              </Note>
            </>
          )}
          {lat != null && (
            <>
              <Row
                label="Latency model"
                value={`${formatNumber(latBase, 0)} ms`}
                tone={latBase === 0 ? 'var(--color-warning)' : 'var(--color-text)'}
              />
              <Note>
                {latBase === 0
                  ? 'Zero-latency baseline — an optimistic assumption no real account has. Re-run a finalist at 30–80 ms to see how much edge survives.'
                  : 'Round-trip latency modelled against the tick stream.'}
              </Note>
            </>
          )}
          {sbt && (sbt.exit_check_bars || 0) > 0 && (
            <>
              <Row
                label="Same-bar SL + TP"
                value={`${sbt.ambiguous_bars ?? 0}/${sbt.exit_check_bars ?? 0} (${formatNumber(sbt.ambiguous_pct, 1)}%)`}
                tone={(sbt.ambiguous_pct ?? 0) > 20 ? 'var(--color-warning)' : 'var(--color-text)'}
              />
              <Note>Share of trades where SL and TP were both touched inside one bar — the intrabar ambiguity the engine had to break. The higher it is, the more the PnL depends on tick ordering rather than the strategy.</Note>
            </>
          )}
          {m.same_bar_reentries != null && (
            <>
              <Row label="Same-bar re-entries" value={formatNumber(m.same_bar_reentries, 0)} tone={(m.same_bar_reentries || 0) > 0 ? 'var(--color-warning)' : 'var(--color-text)'} />
              <Note>Entries opened in the same bar a position just closed. Backtest reopens synchronously; live waits for the async close, so a positive count is a backtest-vs-live trade-count gap.</Note>
            </>
          )}
        </>
      )}

      {showCoverage && (
        <>
          <Heading
            title="DATA COVERAGE"
            help={
              <>
                Whether every day you asked for actually had aggTrades on disk. A backtest over a
                range with holes silently tested fewer days than you think, and any missing day is
                enough to cap the result at EXPERIMENTAL.
              </>
            }
          />
          <Row
            label="Days covered"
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
              {daysMissing.length} day{daysMissing.length === 1 ? '' : 's'} missing: {daysMissing.join(', ')}
            </div>
          )}
        </>
      )}

      {showActor && plan && (
        <>
          <Heading
            title="ACTOR PLAN"
            help={
              <>
                Which indicator actors the engine loaded for this strategy, and whether that plan
                is promotable. A plan built on SCREENING-tier depth actors, or one that skipped an
                indicator with no Nautilus actor, cannot produce a promotable result.
              </>
            }
          />
          {plan.plan?.actors && (
            <Row label="Actors" value={formatNumber(plan.plan.actors.length, 0)} />
          )}
          {plan.is_promotable != null && (
            <Row
              label="Promotable"
              value={plan.is_promotable ? 'yes' : 'no'}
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
              {plan.advisory_unsupported_indicators?.length} unsupported indicator
              {(plan.advisory_unsupported_indicators?.length || 0) === 1 ? '' : 's'}: {plan.advisory_unsupported_indicators?.join(', ')}
            </div>
          )}
          {plan.warning && <Note>{plan.warning}</Note>}
        </>
      )}
    </div>
  )
}

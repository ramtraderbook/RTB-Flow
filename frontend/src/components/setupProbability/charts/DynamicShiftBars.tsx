/**
 * DynamicShiftBars — the "dynamic/sequential" (conditional) probability
 * shift as a tiny two-bar viz (change: spe-ui-upgrade FRONT 2 — data-viz).
 * Reinforces `DynamicProbabilityCard`'s existing "X% -> Y%" text (kept
 * unchanged) with a graphical unconditional-vs-conditional comparison,
 * SAME outcome (`spe-dynamic-conditional-probabilities` JD C1 CRITICAL
 * FIX — never a different-outcome base).
 *
 * CVD safety (dataviz rules): direction is shown by BOTH bar position
 * (stacked, unconditional above / conditional below) AND an explicit
 * arrow + Spanish text label ("sube"/"baja"/"sin cambio") — never color
 * alone. `null` unconditional (no honest base) renders nothing (never
 * fabricates a comparison).
 *
 * JD Round (spe-ui-upgrade) FIX U1 — CRITICAL honesty fix: an
 * INSUFFICIENT_DATA / `null` conditional P̂ used to render the SAME "→ sin
 * cambio" arrow+label as a genuinely measured flat shift ("no idea if it
 * moved" vs "measured, truly no change" is NOT the same claim). The
 * direction row now ONLY renders a real arrow+label when BOTH sides have a
 * real p_hat; otherwise it shows an honest "datos insuficientes" text (no
 * arrow, no "sin cambio") and the aria-label discloses the same. FIX U2 —
 * the unconditional bar's `status` used to be hardcoded `"OK"`; now threads
 * the real `uncondStatus` (the backend can emit DEGRADED with a real p_hat).
 */
import ProbabilityCIBar from './ProbabilityCIBar'
import type { CellStatus } from '../../../hooks/useSetupProbability'
import { NEGATIVE, NEUTRAL, POSITIVE, TEXT_MUTED } from '../setupProbabilityTheme'

interface DynamicShiftBarsProps {
  uncondPHat: number | null | undefined
  uncondN?: number | null
  /** JD FIX U2 — the real backend status of the unconditional counterpart
   * (e.g. `DEGRADED` with a real p_hat). Defaults to `'OK'` only when the
   * caller genuinely has no status to thread (never silently overrides a
   * real value). */
  uncondStatus?: CellStatus | string | null
  condPHat: number | null | undefined
  condN?: number | null
  condStatus?: CellStatus | string | null
  uncondLabel?: string
  condLabel?: string
}

export default function DynamicShiftBars({
  uncondPHat,
  uncondN,
  uncondStatus,
  condPHat,
  condN,
  condStatus,
  uncondLabel = 'Sin condicionar',
  condLabel = 'Condicional',
}: DynamicShiftBarsProps) {
  // Never fabricates a comparison — no honest unconditional base, no chart.
  if (uncondPHat == null) return null

  const insufficientCond = condStatus === 'INSUFFICIENT_DATA' || condPHat == null
  const direction = insufficientCond
    ? null
    : (condPHat as number) > uncondPHat
      ? 'up'
      : (condPHat as number) < uncondPHat
        ? 'down'
        : 'flat'

  const color = direction === 'up' ? POSITIVE : direction === 'down' ? NEGATIVE : NEUTRAL
  const arrow = direction === 'up' ? '▲' : direction === 'down' ? '▼' : '→'
  const directionLabel = direction === 'up' ? 'sube' : direction === 'down' ? 'baja' : 'sin cambio'

  // JD FIX U1 — never claim "sin cambio" (or any direction) when the
  // conditional value is UNKNOWN, not measured-flat.
  const ariaLabel = insufficientCond
    ? 'Cambio dinámico: dato condicional insuficiente'
    : `Cambio dinámico: ${directionLabel}`

  return (
    <div
      data-testid="dynamic-shift-bars"
      role="group"
      aria-label={ariaLabel}
      style={{ display: 'flex', flexDirection: 'column', gap: 4, marginTop: 4 }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <span style={{ width: 76, fontSize: 9, color: TEXT_MUTED }}>{uncondLabel}</span>
        <ProbabilityCIBar compact pHat={uncondPHat} n={uncondN} status={uncondStatus ?? 'OK'} label={uncondLabel} />
      </div>
      {insufficientCond ? (
        <div
          data-testid="dynamic-shift-arrow"
          style={{ fontSize: 10, fontWeight: 'bold', color: TEXT_MUTED, paddingLeft: 76 }}
        >
          datos insuficientes
        </div>
      ) : (
        <div
          data-testid="dynamic-shift-arrow"
          style={{ fontSize: 10, fontWeight: 'bold', color, paddingLeft: 76, display: 'flex', alignItems: 'center', gap: 4, backgroundColor: direction === 'down' ? '#080c1d' : undefined }}
        >
          <span aria-hidden="true" style={direction === 'down' ? { color: NEGATIVE } : undefined}>{arrow}</span>
          <span style={direction === 'down' ? { color: NEGATIVE } : undefined}>{directionLabel}</span>
        </div>
      )}
      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <span style={{ width: 76, fontSize: 9, color: TEXT_MUTED }}>{condLabel}</span>
        <ProbabilityCIBar compact pHat={condPHat} n={condN} status={condStatus} label={condLabel} />
      </div>
    </div>
  )
}

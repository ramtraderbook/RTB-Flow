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
 */
import ProbabilityCIBar from './ProbabilityCIBar'
import type { CellStatus } from '../../../hooks/useSetupProbability'
import { NEGATIVE, NEUTRAL, POSITIVE, TEXT_MUTED } from '../setupProbabilityTheme'

interface DynamicShiftBarsProps {
  uncondPHat: number | null | undefined
  uncondN?: number | null
  condPHat: number | null | undefined
  condN?: number | null
  condStatus?: CellStatus | string | null
  uncondLabel?: string
  condLabel?: string
}

export default function DynamicShiftBars({
  uncondPHat,
  uncondN,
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

  return (
    <div
      data-testid="dynamic-shift-bars"
      role="group"
      aria-label={`Cambio dinámico: ${directionLabel}`}
      style={{ display: 'flex', flexDirection: 'column', gap: 4, marginTop: 4 }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <span style={{ width: 76, fontSize: 9, color: TEXT_MUTED }}>{uncondLabel}</span>
        <ProbabilityCIBar compact pHat={uncondPHat} n={uncondN} status="OK" label={uncondLabel} />
      </div>
      <div
        data-testid="dynamic-shift-arrow"
        style={{ fontSize: 10, fontWeight: 'bold', color, paddingLeft: 76, display: 'flex', alignItems: 'center', gap: 4 }}
      >
        <span aria-hidden="true">{arrow}</span>
        <span>{directionLabel}</span>
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <span style={{ width: 76, fontSize: 9, color: TEXT_MUTED }}>{condLabel}</span>
        <ProbabilityCIBar compact pHat={condPHat} n={condN} status={condStatus} label={condLabel} />
      </div>
    </div>
  )
}

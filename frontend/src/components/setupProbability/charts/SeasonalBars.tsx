/**
 * SeasonalBars — Study F (seasonal template) hit-rate-by-bucket bar chart
 * (change: spe-ui-upgrade FRONT 2 — data-viz). Replaces the old hardcoded
 * "not available" placeholder in `CellDetail` now that Study F actually
 * ships buckets (`backend/probability/studies/seasonal.py`,
 * `runner.py::_mine_study_f`).
 *
 * One `ProbabilityCIBar` row per bucket (month/weekday/hour) — reuses that
 * primitive's own INSUFFICIENT_DATA handling (grey/hatched placeholder,
 * `—` label), so a thin-history bucket is NEVER rendered as a fabricated
 * `0,0%` (spec.md "Thin history yields honest INSUFFICIENT_DATA").
 */
import ProbabilityCIBar from './ProbabilityCIBar'
import type { CellStatus } from '../../../hooks/useSetupProbability'
import { TEXT_MUTED } from '../setupProbabilityTheme'

export interface SeasonalBucket {
  key: string
  label: string
  p_hat: number | null
  ci_low: number | null
  ci_high: number | null
  n: number
  status: CellStatus
}

interface SeasonalBarsProps {
  buckets: SeasonalBucket[]
  title?: string
}

export default function SeasonalBars({ buckets, title }: SeasonalBarsProps) {
  if (!buckets || buckets.length === 0) return null
  return (
    <div data-testid="seasonal-bars" role="group" aria-label={title || 'Estacionalidad'}>
      {title && <div style={{ color: TEXT_MUTED, fontSize: 10, fontWeight: 'bold', marginBottom: 4 }}>{title}</div>}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
        {buckets.map((b) => (
          <div
            key={b.key}
            data-testid={`seasonal-bar-${b.key}`}
            style={{ display: 'flex', alignItems: 'center', gap: 8 }}
          >
            <span style={{ width: 30, fontSize: 10, color: TEXT_MUTED }}>{b.label}</span>
            <ProbabilityCIBar
              compact
              pHat={b.p_hat}
              ciLow={b.ci_low}
              ciHigh={b.ci_high}
              n={b.n}
              status={b.status}
              label={b.label}
            />
          </div>
        ))}
      </div>
    </div>
  )
}

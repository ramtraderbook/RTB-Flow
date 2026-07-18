/**
 * OutcomeComparisonBars — grouped horizontal P̂+CI bars across a single
 * context's outcomes (e.g. Study B's `break_both` / `break_only_one_va_
 * extreme` / `walks_va_end_to_end` for the SAME `opening_context`), change:
 * spe-ui-upgrade FRONT 2 — data-viz. Fed by
 * `chartData.ts::findOutcomeSiblings`, which only ever groups cells sharing
 * every filter EXCEPT `outcome_key` — never a cross-context comparison.
 */
import ProbabilityCIBar from './ProbabilityCIBar'
import type { CellStatus } from '../../../hooks/useSetupProbability'
import { TEXT_MUTED, TEXT_SECONDARY } from '../setupProbabilityTheme'

export interface OutcomeComparisonItem {
  key: string
  label: string
  p_hat: number | null
  ci_low: number | null
  ci_high: number | null
  n: number
  status: CellStatus
}

interface OutcomeComparisonBarsProps {
  items: OutcomeComparisonItem[]
  title?: string
}

export default function OutcomeComparisonBars({ items, title }: OutcomeComparisonBarsProps) {
  if (!items || items.length < 2) return null
  return (
    <div data-testid="outcome-comparison-bars" role="group" aria-label={title || 'Comparación de resultados'}>
      {title && <div style={{ color: TEXT_MUTED, fontSize: 10, fontWeight: 'bold', marginBottom: 4 }}>{title}</div>}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        {items.map((it) => (
          <div
            key={it.key}
            data-testid={`outcome-comparison-${it.key}`}
            style={{ display: 'flex', alignItems: 'center', gap: 8 }}
          >
            <span style={{ minWidth: 130, fontSize: 10, color: TEXT_SECONDARY }}>{it.label}</span>
            <ProbabilityCIBar
              compact
              pHat={it.p_hat}
              ciLow={it.ci_low}
              ciHigh={it.ci_high}
              n={it.n}
              status={it.status}
              label={it.label}
            />
          </div>
        ))}
      </div>
    </div>
  )
}

/**
 * ProbabilityCIBar — the SPE data-viz "core mark" (change: spe-ui-upgrade
 * FRONT 2 — data-viz). A horizontal 0-100% bar for P̂ with the Wilson
 * `[ci_low, ci_high]` interval drawn as a whisker/error band over it.
 * Reused compact in `ScenarioBoard` cards + `StudyExplorer` rows +
 * `SeasonalBars`/`OutcomeComparisonBars`, larger (non-`compact`) in
 * `CellDetail`.
 *
 * Inline SVG only — no chart library (project has none and stays that way).
 *
 * Honesty (dataviz rules): `status === 'INSUFFICIENT_DATA'` (or a `null`
 * `pHat`) NEVER renders a fabricated 0%-width bar — it renders a full-width
 * grey/hatched placeholder instead, with the direct label showing `—`, never
 * `0,0%`. Color: the fill uses the shared `ACCENT` violet token (magnitude,
 * not a status color) — text stays in ink tokens. Every instance carries an
 * `aria-label` + `title` with the EXACT P̂/N/CI numbers for a hover tooltip
 * and screen-reader accessibility, per-mark, even though the SVG track/
 * whisker itself is `aria-hidden` (decorative — the accessible name is the
 * wrapper's).
 */
import { useId } from 'react'
import { formatNumber } from '../../../utils/format'
import type { CellStatus } from '../../../hooks/useSetupProbability'
import { BORDER, MONO, TEXT_MUTED, TEXT_PRIMARY, TEXT_SECONDARY } from '../setupProbabilityTheme'

// Probability magnitude is data, independent of the interactive chrome accent.
const PROBABILITY_COLOR = '#a78bfa'

/** Shared by every SPE chart primitive so "62,0%" formats identically
 * everywhere (was previously duplicated verbatim in CellDetail/
 * ScenarioBoard/StudyExplorer). */
export function formatProbability(p: number | null | undefined): string {
  // JD FIX U7 — `!Number.isFinite` also catches `Infinity`/`-Infinity`
  // (not just `NaN`), so a broken/non-finite pHat never renders a
  // nonsensical "%" label.
  if (p == null || !Number.isFinite(p)) return '—'
  return formatNumber(p * 100, 1) + '%'
}

export interface ProbabilityCIBarProps {
  pHat: number | null | undefined
  ciLow?: number | null
  ciHigh?: number | null
  n?: number | null
  status?: CellStatus | string | null
  /** Accessible-name prefix (e.g. "P̂ actual", "Ene", "romper VAH") —
   * prepended to the aria-label so multiple bars on one page announce
   * distinctly. */
  label?: string
  /** Smaller footprint for table rows / grid cards (default: larger, for
   * CellDetail's single "core mark"). */
  compact?: boolean
  color?: string
}

export default function ProbabilityCIBar({
  pHat,
  ciLow,
  ciHigh,
  n,
  status,
  label,
  compact = false,
  color = PROBABILITY_COLOR,
}: ProbabilityCIBarProps) {
  const patternId = useId()
  // JD FIX U7 — a NaN pHat used to bypass this guard (`pHat == null` is
  // `false` for `NaN`), reaching `width={NaN}` below and producing a broken
  // SVG. Treat any non-finite pHat as insufficient too.
  const insufficient = status === 'INSUFFICIENT_DATA' || pHat == null || !Number.isFinite(pHat)

  const pctLabel = formatProbability(pHat)
  const ciLabel =
    ciLow != null && ciHigh != null ? `CI [${formatProbability(ciLow)} – ${formatProbability(ciHigh)}]` : null
  const nLabel = n != null ? `N=${formatNumber(n, 0)}` : null

  const ariaLabel = [label, `P̂ ${pctLabel}`, nLabel, ciLabel].filter(Boolean).join(' · ')

  const barPct = insufficient ? 0 : Math.max(0, Math.min(100, (pHat as number) * 100))
  const ciLowPct = ciLow != null ? Math.max(0, Math.min(100, ciLow * 100)) : null
  const ciHighPct = ciHigh != null ? Math.max(0, Math.min(100, ciHigh * 100)) : null

  const barHeight = compact ? 8 : 14

  return (
    <div
      role="img"
      aria-label={ariaLabel}
      title={ariaLabel}
      data-testid="probability-ci-bar"
      style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}
    >
      <svg
        width="100%"
        height={barHeight}
        viewBox={`0 0 100 ${barHeight}`}
        preserveAspectRatio="none"
        aria-hidden="true"
        style={{ flex: 1, minWidth: 40 }}
      >
        <defs>
          <pattern id={patternId} width={6} height={6} patternTransform="rotate(45)" patternUnits="userSpaceOnUse">
            <line x1={0} y1={0} x2={0} y2={6} stroke={TEXT_MUTED} strokeWidth={2} />
          </pattern>
        </defs>
        {/* Recessive baseline track — the 0 anchor every bar grows from. */}
        <rect x={0} y={0} width={100} height={barHeight} rx={barHeight / 2} fill={BORDER} />
        {insufficient ? (
          <rect
            data-testid="probability-ci-bar-hatch"
            x={0}
            y={0}
            width={100}
            height={barHeight}
            rx={barHeight / 2}
            fill={`url(#${patternId})`}
            opacity={0.6}
          />
        ) : (
          <>
            <rect x={0} y={0} width={barPct} height={barHeight} rx={barHeight / 2} fill={color} />
            {ciLowPct != null && ciHighPct != null && (
              <g stroke={TEXT_SECONDARY} strokeWidth={1}>
                <line x1={ciLowPct} x2={ciHighPct} y1={barHeight / 2} y2={barHeight / 2} />
                <line x1={ciLowPct} x2={ciLowPct} y1={barHeight * 0.15} y2={barHeight * 0.85} />
                <line x1={ciHighPct} x2={ciHighPct} y1={barHeight * 0.15} y2={barHeight * 0.85} />
              </g>
            )}
          </>
        )}
      </svg>
      <span
        style={{
          fontFamily: MONO,
          fontSize: compact ? 10 : 15,
          fontWeight: 'bold',
          color: TEXT_PRIMARY,
          minWidth: compact ? 38 : 54,
          textAlign: 'right',
          whiteSpace: 'nowrap',
        }}
      >
        {pctLabel}
      </span>
    </div>
  )
}

/**
 * RangeStatBar — compact horizontal range bar for the MFE/MAE/time-to-touch
 * descriptive stats (change: spe-ui-upgrade FRONT 2 — data-viz). The wire
 * only ever carries FOUR summary numbers per metric (`{mean, std, p50,
 * p90}`, `backend/probability/stats/descriptives.py`) — this renders
 * EXACTLY those four, honestly, never a fabricated histogram:
 *   - p50 -> an >=8px dot marker (the "typical" outcome)
 *   - p90 -> the whisker end (the tail)
 *   - mean -> a thin tick
 *   - std -> a low-opacity band spanning [mean-std, mean+std]
 * A `0` baseline tick is always drawn (mfe/mae bps can straddle zero).
 */
import { formatNumber } from '../../../utils/format'
import { BORDER, MONO, TEXT_MUTED, TEXT_PRIMARY, TEXT_SECONDARY } from '../setupProbabilityTheme'

// Statistical marks are data, independent of the interactive chrome accent.
const STAT_COLOR = '#a78bfa'

export interface RangeStat {
  mean: number | null
  std: number | null
  p50: number | null
  p90: number | null
}

interface RangeStatBarProps {
  stat?: RangeStat | null
  unit?: string
  label?: string
}

function fmt(v: number | null | undefined, unit: string): string {
  return v == null ? '—' : `${formatNumber(v)}${unit ? ' ' + unit : ''}`
}

export default function RangeStatBar({ stat, unit = '', label }: RangeStatBarProps) {
  const hasAny = !!stat && (stat.mean != null || stat.p50 != null || stat.p90 != null)
  if (!hasAny) {
    return (
      <div data-testid="range-stat-bar-empty" style={{ color: TEXT_MUTED, fontSize: 10 }}>
        —
      </div>
    )
  }
  const s = stat as RangeStat
  const bandLow = s.mean != null && s.std != null ? s.mean - s.std : null
  const bandHigh = s.mean != null && s.std != null ? s.mean + s.std : null
  const values = [s.mean, s.p50, s.p90, bandLow, bandHigh, 0].filter(
    (v): v is number => v != null && Number.isFinite(v),
  )
  const min = Math.min(...values)
  const max = Math.max(...values)
  const span = max - min || 1
  const toPct = (v: number) => ((v - min) / span) * 100

  const zeroPct = toPct(0)
  const meanPct = s.mean != null ? toPct(s.mean) : null
  const p50Pct = s.p50 != null ? toPct(s.p50) : null
  const p90Pct = s.p90 != null ? toPct(s.p90) : null
  const bandLowPct = bandLow != null ? toPct(bandLow) : null
  const bandHighPct = bandHigh != null ? toPct(bandHigh) : null

  const ariaLabel = [
    label,
    `media ${fmt(s.mean, unit)}`,
    `desvío ${fmt(s.std, unit)}`,
    `p50 ${fmt(s.p50, unit)}`,
    `p90 ${fmt(s.p90, unit)}`,
  ]
    .filter(Boolean)
    .join(' · ')

  return (
    <div
      role="img"
      aria-label={ariaLabel}
      title={ariaLabel}
      data-testid="range-stat-bar"
      style={{ display: 'flex', alignItems: 'center', gap: 8 }}
    >
      <div style={{ position: 'relative', flex: 1, minWidth: 60, height: 14 }}>
        <svg
          width="100%"
          height={14}
          viewBox="0 0 100 14"
          preserveAspectRatio="none"
          aria-hidden="true"
          style={{ position: 'absolute', inset: 0 }}
        >
          <line x1={0} x2={100} y1={7} y2={7} stroke={BORDER} strokeWidth={1} />
          <line x1={zeroPct} x2={zeroPct} y1={2} y2={12} stroke={BORDER} strokeWidth={1} />
          {bandLowPct != null && bandHighPct != null && (
            <rect
              data-testid="range-stat-bar-std-band"
              x={Math.min(bandLowPct, bandHighPct)}
              y={4}
              width={Math.abs(bandHighPct - bandLowPct)}
              height={6}
              fill={STAT_COLOR}
              opacity={0.18}
            />
          )}
          {p90Pct != null && (
            <line
              data-testid="range-stat-bar-p90-mark"
              x1={p90Pct}
              x2={p90Pct}
              y1={1}
              y2={13}
              stroke={TEXT_SECONDARY}
              strokeWidth={2}
            />
          )}
          {meanPct != null && (
            <line
              data-testid="range-stat-bar-mean-mark"
              x1={meanPct}
              x2={meanPct}
              y1={3}
              y2={11}
              stroke={TEXT_MUTED}
              strokeWidth={1}
            />
          )}
        </svg>
        {p50Pct != null && (
          <span
            data-testid="range-stat-bar-p50-mark"
            style={{
              position: 'absolute',
              left: `${p50Pct}%`,
              top: '50%',
              width: 8,
              height: 8,
              marginLeft: -4,
              marginTop: -4,
              borderRadius: '50%',
              background: STAT_COLOR,
              display: 'block',
            }}
          />
        )}
      </div>
      <span style={{ fontFamily: MONO, fontSize: 10, color: TEXT_PRIMARY, whiteSpace: 'nowrap' }}>
        p50 {fmt(s.p50, unit)} · p90 {fmt(s.p90, unit)}
      </span>
    </div>
  )
}

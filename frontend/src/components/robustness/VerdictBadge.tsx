/**
 * VerdictBadge — client-side ROBUST/CAUTION/REJECT heuristic badge.
 *
 * IMPORTANT: this is a UI-side estimate only. `RobustnessReport` has no
 * `verdict`/`promotion_gate` field — the badge computes its label purely
 * from `overfit_stats.dsr`/`overfit_stats.pbo` via `robustnessVerdict.js`.
 * The disclaimer below is ALWAYS rendered in the DOM (not a hover-only
 * tooltip) so it can never be missed.
 */
import { verdict, VERDICT_COLORS } from '../../utils/robustnessVerdict'

interface VerdictBadgeProps {
  dsr: number | null
  pbo: number | null
}

const styles = {
  wrapper: {
    display: 'flex',
    flexDirection: 'column' as const,
    gap: 4,
  },
  badge: (bg: string) => ({
    display: 'inline-block',
    padding: '4px 12px',
    borderRadius: 4,
    fontSize: 12,
    fontWeight: 'bold' as const,
    letterSpacing: '0.06em',
    color: 'white',
    background: bg,
    width: 'fit-content',
  }),
  disclaimer: {
    color: '#6b7280',
    fontSize: 9,
    fontStyle: 'italic' as const,
  },
}

export default function VerdictBadge({ dsr, pbo }: VerdictBadgeProps) {
  const label = verdict(dsr, pbo)
  const colors = VERDICT_COLORS[label]

  return (
    <div style={styles.wrapper}>
      <span style={{ ...styles.badge(colors.bg), color: colors.fg }}>
        {label}
      </span>
      {label === 'INSUFFICIENT' && (
        <span style={styles.disclaimer}>datos insuficientes (n_trials/n_trades bajo) — no es un REJECT</span>
      )}
      <span style={styles.disclaimer}>
        estimación local, no un gate de promoción del backend
      </span>
    </div>
  )
}

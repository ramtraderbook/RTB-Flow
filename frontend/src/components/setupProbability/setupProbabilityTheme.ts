/**
 * setupProbabilityTheme.ts — Shared style tokens for the Setup Probability
 * Engine (SPE) UI, copied from `frontend/src/components/robustness/robustnessTheme.ts`
 * (design.md Decision I: mirror the proven RobustnessPanel composition),
 * aligned to `docs/FRONTEND_STYLE_GUIDE.md`.
 *
 * Probability charts and conditional-data badges retain their violet accent;
 * controls use the separate Neural chrome accent.
 *
 * Rules encoded here (single source of truth):
 * - Decision text uses the pure semantic colors (§2): positive #22c55e,
 *   negative #ef4444, warning #f59e0b, neutral #94a3b8.
 * - Chrome (borders/text/panels) uses the §8 palette.
 * - Numbers render in JetBrains Mono via the `.font-mono` class (§9); the
 *   `MONO` constant is only for inline-style callsites that can't take a class.
 */

// Semantic decision colors (§2) — pure, for TEXT/status.
export const POSITIVE = '#22c55e'
export const NEGATIVE = '#ef4444'
export const WARNING = '#f59e0b'
export const NEUTRAL = '#94a3b8'

// Chrome (§8).
export const BORDER = 'var(--color-border)'
export const BORDER_SUBTLE = 'var(--color-border-row)'
export const PANEL = 'var(--color-panel)'
export const PANEL_ALT = 'var(--color-panel-alt)'
export const ROW_ALT = 'var(--color-row-alt)'
export const TEXT_PRIMARY = 'var(--color-text)'
export const TEXT_SECONDARY = 'var(--color-text-secondary)'
export const TEXT_MUTED = 'var(--color-text-muted)'
export const INPUT_BG = 'var(--color-panel-alt)'
export const CHROME_ACCENT = 'var(--color-primary)'

// Probability chart and conditional-data accent (not navigation chrome).
export const ACCENT = '#a78bfa'

export const MONO = "'JetBrains Mono', monospace"

/** Cell/scenario `status` -> semantic chrome (mirrors
 * `utils/robustnessVerdict.ts`'s VERDICT_COLORS map): OK is green (real
 * P̂/N/CI), INSUFFICIENT_DATA is neutral gray (honestly "can't tell", never
 * red), DEGRADED is amber (computed but under a data-quality caveat). */
export interface StatusChrome {
  color: string
  label: string
}

export function cellStatusChrome(status?: string | null): StatusChrome {
  switch (status) {
    case 'OK':
      return { color: POSITIVE, label: 'OK' }
    case 'INSUFFICIENT_DATA':
      return { color: NEUTRAL, label: 'DATOS INSUFICIENTES' }
    case 'DEGRADED':
      return { color: WARNING, label: 'DEGRADADO' }
    default:
      return { color: NEUTRAL, label: String(status || 'DESCONOCIDO').toUpperCase() }
  }
}

/** Build-job lifecycle status -> semantic chrome (mirrors
 * `robustnessTheme.statusChrome`). `cancelled` stays neutral, never the red
 * of a failed run. */
export function jobStatusChrome(status?: string | null): StatusChrome {
  switch (status) {
    case 'queued':
      return { color: NEUTRAL, label: 'EN COLA' }
    case 'running':
      return { color: WARNING, label: 'EN CURSO' }
    case 'completed':
      return { color: POSITIVE, label: 'COMPLETADO' }
    case 'failed':
      return { color: NEGATIVE, label: 'ERROR' }
    case 'cancelled':
      return { color: NEUTRAL, label: 'CANCELADO' }
    case 'not_found':
      return { color: NEUTRAL, label: 'NO ENCONTRADO' }
    default:
      return { color: NEUTRAL, label: String(status || 'UNKNOWN').toUpperCase() }
  }
}

/**
 * robustnessTheme.ts — Shared style tokens for the Paso 6 Robustness UI,
 * aligned to docs/FRONTEND_STYLE_GUIDE.md.
 *
 * Rules encoded here (single source of truth, so the ~40 hardcoded hexes
 * that used to drift across the robustness components live in ONE place):
 * - Decision text uses the pure semantic colors (§2): positive #22c55e,
 *   negative #ef4444, warning #f59e0b, neutral #94a3b8. The lighter variants
 *   (#4ade80/#f87171/#fbbf24) are for backgrounds/bars ONLY, never decision text.
 * - Chrome (borders/text/panels) uses the global §8 Neural tokens.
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
export const ACCENT = 'var(--color-primary)'

export const MONO = "'JetBrains Mono', monospace"

/** Job lifecycle status → semantic chrome. `cancelled` is neutral/warning,
 * NOT the red of a failed run (the operator asked for it — not a failure). */
export interface StatusChrome {
  color: string
  label: string
}

export function statusChrome(status?: string | null): StatusChrome {
  switch (status) {
    case 'running':
      return { color: WARNING, label: 'EN CURSO' }
    case 'done':
      return { color: POSITIVE, label: 'COMPLETADO' }
    case 'error':
      return { color: NEGATIVE, label: 'ERROR' }
    case 'cancelled':
      return { color: NEUTRAL, label: 'CANCELADO' }
    case 'not_found':
      return { color: NEUTRAL, label: 'NO ENCONTRADO' }
    default:
      return { color: NEUTRAL, label: String(status || 'UNKNOWN').toUpperCase() }
  }
}

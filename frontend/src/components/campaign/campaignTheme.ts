/**
 * campaignTheme.ts — Shared style tokens for the campaign governance UI
 * (Phase 6, `campaign-governance-layer`), aligned to
 * `docs/FRONTEND_STYLE_GUIDE.md`. Mirrors `components/robustness/robustnessTheme.ts`
 * (same token values) so this NEW read-only surface stays visually consistent
 * with the sibling Robustness panel instead of inventing its own palette.
 */

// Semantic decision colors (§2) — pure, for TEXT/status.
export const POSITIVE = '#22c55e'
export const NEGATIVE = '#ef4444'
export const WARNING = '#f59e0b'
export const NEUTRAL = '#94a3b8'
// Distinct from NEGATIVE — an ENGINE_ERROR is a crash record, not a FAIL
// verdict; conflating the two colors would make an operator misread "the
// gate crashed" as "the gate rejected the candidate".
export const ENGINE_ERROR_COLOR = '#a855f7'

// Chrome (§8).
export const BORDER = 'var(--color-border)'
export const PANEL = 'var(--color-panel)'
export const ROW_ALT = 'var(--color-row-alt)'
export const TEXT_PRIMARY = 'var(--color-text)'
export const TEXT_SECONDARY = 'var(--color-text-secondary)'
export const TEXT_MUTED = 'var(--color-text-muted)'
export const INPUT_BG = 'var(--color-panel-alt)'
// Hex is required by list selection backgrounds that append an alpha suffix.
export const ACCENT = '#4F46E5'

export const MONO = "'JetBrains Mono', monospace"

export interface Chrome {
  bg: string
  fg: string
}

/** Gate verdict (`campaign.contracts.Verdict`) → badge chrome. Rendered
 * VERBATIM, never recomputed client-side — this module only maps a color. */
export const VERDICT_CHROME: Record<string, Chrome> = {
  PASS: { bg: '#16a34a', fg: '#f0fdf4' },
  FAIL: { bg: '#dc2626', fg: '#fef2f2' },
  INCONCLUSIVE: { bg: '#4b5563', fg: '#f3f4f6' },
  ENGINE_ERROR: { bg: ENGINE_ERROR_COLOR, fg: '#faf5ff' },
}

export function verdictChrome(verdict: string | null | undefined): Chrome {
  if (!verdict) return VERDICT_CHROME.INCONCLUSIVE
  return VERDICT_CHROME[verdict] || VERDICT_CHROME.INCONCLUSIVE
}

/** `oos_status` (`"reserved" | "revealed" | "consumed"`, NEVER the reserved
 * dates themselves) → badge chrome + Spanish label. Deliberately NOT
 * green/red — spending the campaign's one OOS look is neither "good" nor
 * "bad" on its own. */
export const OOS_STATUS_CHROME: Record<string, Chrome & { label: string }> = {
  reserved: { bg: '#374151', fg: '#e5e7eb', label: 'RESERVADA (no revelada)' },
  revealed: { bg: '#b45309', fg: '#fffbeb', label: 'REVELADA' },
  consumed: { bg: '#0e7490', fg: '#ecfeff', label: 'CONSUMIDA' },
}

export function oosStatusChrome(status: string | null | undefined): Chrome & { label: string } {
  // `String(status)` here would render the badge as literally "OOS: null"
  // / "OOS: undefined" — an unknown/missing status needs its own explicit
  // marker, not a stringified JS primitive (Judgment Day finding I).
  if (!status) return { bg: '#374151', fg: '#e5e7eb', label: 'DESCONOCIDO' }
  return OOS_STATUS_CHROME[status] || { bg: '#374151', fg: '#e5e7eb', label: status.toUpperCase() }
}

/** Candidate/campaign lifecycle state (`campaign.states.CampaignState` /
 * `campaigns.status`) → badge chrome. Rendered verbatim; this only picks a
 * color band: the absorbing reject state is red, the terminal success state
 * is green, everything mid-ladder is neutral progress blue. */
export function stateChrome(state: string | null | undefined): Chrome {
  if (state === 'CANDIDATE_REJECTED') return { bg: NEGATIVE, fg: '#fef2f2' }
  if (state === 'APPROVED_FOR_REAL') return { bg: POSITIVE, fg: '#f0fdf4' }
  return { bg: '#1d4ed8', fg: '#eff6ff' }
}

/**
 * conditionalLabels.ts — Spanish label maps for the "dynamic/sequential"
 * (conditional) probability layer (change: spe-dynamic-conditional-
 * probabilities). Shared by `ScenarioBoard`, `StudyExplorer` and
 * `CellDetail` so the precondition/outcome vocabulary
 * (`backend/probability/events/specs_phase1.py`, "Dynamic/sequential
 * (CONDITIONAL) probabilities" section) is translated in exactly ONE place.
 *
 * Unknown keys never throw or render blank — they fall back to a
 * lightly-humanized version of the raw key (`_` -> space), so a future
 * precondition/outcome added on the backend degrades honestly instead of
 * breaking the UI.
 */

const PRECONDITION_LABELS: Record<string, string> = {
  onl_first: 'ya tocó ONL',
  onh_first: 'ya tocó ONH',
  vah_first: 'ya rompió VAH',
  val_first: 'ya rompió VAL',
  up_first: 'el IB ya rompió al alza',
  down_first: 'el IB ya rompió a la baja',
}

const PRECONDITION_BADGE_LABELS: Record<string, string> = {
  onl_first: 'ONL YA TOCADO',
  onh_first: 'ONH YA TOCADO',
  vah_first: 'VAH YA ROTO',
  val_first: 'VAL YA ROTO',
  up_first: 'IB ROTO AL ALZA',
  down_first: 'IB ROTO A LA BAJA',
}

const OUTCOME_LABELS: Record<string, string> = {
  touch_onh: 'tocar ONH',
  touch_onl: 'tocar ONL',
  break_vah: 'romper VAH',
  break_val: 'romper VAL',
  walks_end_to_end: 'recorrer la VA de punta a punta',
  extend_0_5x: 'extender 0,5x el rango IB',
  extend_1_0x: 'extender 1x el rango IB',
  extend_1_5x: 'extender 1,5x el rango IB',
  extend_2_0x: 'extender 2x el rango IB',
  // spe-ui-upgrade FRONT 2 — base (unconditional) study outcome keys
  // (`backend/probability/events/specs_phase1.py`), needed by
  // `OutcomeComparisonBars` to label siblings of the SAME context
  // (`chartData.ts::findOutcomeSiblings`). Distinct string constants from
  // the conditional outcome keys above (e.g. Study B's base `break_both`
  // vs the conditional `break_vah`/`break_val` — never the same key).
  break_only_one_va_extreme: 'romper solo un extremo de la VA',
  break_both: 'romper ambos extremos de la VA',
  walks_va_end_to_end: 'recorrer la VA de punta a punta',
  break_at_least_one_on_extreme: 'romper al menos un extremo ON',
  break_only_one_on_extreme: 'romper solo un extremo ON',
  break_both_on_extremes: 'romper ambos extremos ON',
  failed_onl_touch_onh: 'falló ONL, tocó ONH',
  failed_onh_touch_onl: 'falló ONH, tocó ONL',
  break_ib: 'romper el IB',
  touch_gap: 'tocar el gap',
  touch_half_gap: 'tocar el medio gap',
  hit_rate_positive: 'retorno positivo',
}

/** "Dado que {precondition}" phrasing — e.g. "ya tocó ONL". */
export function preconditionLabel(precondition?: string | null): string {
  if (!precondition) return '—'
  return PRECONDITION_LABELS[precondition] ?? precondition.replace(/_/g, ' ')
}

/** Compact upper-case phrasing for the small "active precondition" badge. */
export function preconditionBadgeLabel(precondition?: string | null): string {
  if (!precondition) return 'CONDICIONAL'
  return PRECONDITION_BADGE_LABELS[precondition] ?? precondition.toUpperCase().replace(/_/g, ' ')
}

/** The conditional outcome being measured — e.g. "tocar ONH". */
export function outcomeLabel(outcomeKey?: string | null): string {
  if (!outcomeKey) return '—'
  return OUTCOME_LABELS[outcomeKey] ?? outcomeKey.replace(/_/g, ' ')
}

// spe-ui-explainers — plain-language descriptions of the OPENING CONTEXT a
// Scenario Board card's title names (e.g. "ABOVE_PRIOR_VAH"), used as a
// hover tooltip so a trader doesn't have to decode the raw enum by eye.
// Distinct from OUTCOME_LABELS above: a context is WHERE price opened, an
// outcome is WHAT the card measures — this module already keeps them
// separate constants (see conditionalOutcomeLabel docstring below).
const OPENING_CONTEXT_DESCRIPTIONS: Record<string, string> = {
  ABOVE_PRIOR_VAH: 'abrió por encima del VAH previo (arriba del área de valor)',
  BELOW_PRIOR_VAL: 'abrió por debajo del VAL previo (abajo del área de valor)',
  INSIDE_PRIOR_VA: 'abrió dentro del área de valor previa (entre VAL y VAH)',
  INSIDE_PRIOR_RANGE: 'abrió dentro del rango del día previo, pero fuera del área de valor',
  ABOVE_ONH: 'abrió por encima del máximo de la sesión nocturna (ONH)',
  BELOW_ONL: 'abrió por debajo del mínimo de la sesión nocturna (ONL)',
  INSIDE_ON_RANGE: 'abrió dentro del rango de la sesión nocturna (entre ONL y ONH)',
  GAP_UP: 'abrió con gap alcista respecto al cierre del día previo',
  GAP_DOWN: 'abrió con gap bajista respecto al cierre del día previo',
  NO_GAP: 'abrió sin gap respecto al cierre del día previo',
}

/** Hover-tooltip text for a card's opening-context title — e.g. "abrió por
 * encima del VAH previo...". Unknown/future contexts degrade to a lightly-
 * humanized version of the raw key (never blank, never throws). */
export function openingContextDescription(context?: string | null): string {
  if (!context) return '—'
  return OPENING_CONTEXT_DESCRIPTIONS[context] ?? context.replace(/_/g, ' ').toLowerCase()
}

/** `cell_key` convention (`stats/conditional.py`):
 * `f"{context}|{precondition}::{outcome_key}"` — the literal `|` makes a
 * conditional cell visually unmistakable from a base one (base cell_keys
 * never contain `|`). Shared detector so every component agrees on what
 * counts as "conditional". */
export function isConditionalCellKey(cellKey?: string | null): boolean {
  return typeof cellKey === 'string' && cellKey.includes('|')
}

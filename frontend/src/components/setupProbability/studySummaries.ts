/**
 * studySummaries.ts — concise (1-2 line) Spanish explanations of what each
 * Setup Probability Engine Study focuses on, shown in `StudyExplorer`
 * alongside the study picker (change: spe-ui-explainers) so a trader isn't
 * left relying solely on the raw English `description` text returned by
 * `GET /api/research/studies` (`spec.md`'s own study definitions).
 *
 * Unknown/future study ids (not yet in this map) degrade to `null` — never
 * a fabricated summary — the caller falls back to the study's own raw
 * `description` field in that case.
 */
export const STUDY_SUMMARIES: Record<string, string> = {
  A: 'Extremos Overnight — dado dónde abrió respecto al máximo/mínimo de la sesión nocturna (ONH/ONL), P(romper uno o ambos extremos, o fallar uno y tocar el opuesto).',
  B: 'Área de Valor del día previo (estudio principal) — dado dónde abrió respecto a la VA de ayer (VAH/VAL/VPOC), P(romper un extremo / romper ambos / caminar la VA de punta a punta).',
  C: 'Initial Balance — la primera hora define un rango (IB); P(romperlo) y P(extenderlo 0,5x / 1x / 1,5x / 2x) según la dirección de la ruptura.',
  D: 'Gap — P(tocar el gap / el medio gap) contra el cierre de ayer, según el tipo de apertura.',
  E: 'Volatilidad dinámica — usa la volatilidad reciente (14 sesiones) como filtro de día normal vs. anormal sobre el pipeline del Estudio A.',
  F: 'Estacionalidad — retornos por mes / día de semana / hora; prueba de extensibilidad (no usa Volume Profile).',
}

/** Never fabricates a summary for an unknown study id — returns `null` so
 * the caller can fall back to the study's own raw `description`. */
export function studySummaryFor(studyId?: string | null): string | null {
  if (!studyId) return null
  return STUDY_SUMMARIES[studyId] ?? null
}

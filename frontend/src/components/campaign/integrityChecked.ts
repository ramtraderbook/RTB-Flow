/**
 * integrityChecked.ts — explains WHY a `StagePanel.integrity_checked` is
 * true/false in operator-facing Spanish, mirroring the reasoning in
 * `backend_nautilus/campaign/reporting.py`'s module docstring
 * (`_recompute_verdict`, `_NOT_RECOMPUTABLE_BY_DESIGN`) without importing
 * any backend code — this is display text only, the actual verification
 * already happened server-side before this StagePanel was ever produced.
 */
import type { StagePanel } from './campaignApi'

// Mirrors `reporting._NOT_RECOMPUTABLE_BY_DESIGN` — these two gate_ids are
// NEVER recomputed, by design, regardless of their stored verdict.
const NOT_RECOMPUTABLE_BY_DESIGN = new Set(['static_validation', 'smoke'])

export function integrityCheckedExplanation(stage: Pick<StagePanel, 'present' | 'integrity_checked' | 'verdict' | 'gate_id'>): string {
  if (!stage.present) {
    return 'No hay evidencia persistida para este stage — no aplica verificación de integridad.'
  }
  if (stage.integrity_checked) {
    return 'El veredicto mostrado fue RE-DERIVADO desde el agregado per-item que este gate ya persistió, y coincidió con el veredicto almacenado.'
  }
  if (stage.verdict === 'ENGINE_ERROR') {
    return 'Fila de error de motor — no hay agregado del que re-derivar un veredicto; se muestra tal cual, sin re-verificación.'
  }
  if (NOT_RECOMPUTABLE_BY_DESIGN.has(stage.gate_id)) {
    return 'Este gate no es re-derivable de forma estructuralmente probada desde su evidencia — se muestra el veredicto almacenado, EN CONFIANZA, sin re-verificación.'
  }
  return 'Se muestra el veredicto almacenado sin re-verificación.'
}

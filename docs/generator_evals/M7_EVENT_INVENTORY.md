# M7 — Inventario de eventos y señales de calidad del Generador

M7 **no crea un log ni una tabla nuevos**: el reporte de calidad es una proyección de solo lectura sobre lo que ya persiste el Generador.

| Fuente existente | Dónde | Qué aporta al reporte |
|---|---|---|
| Actividad en vivo (`_emit_activity`) | `backend/generator/llm_designer/iterator.py:416` | Etapas en curso (efímeras; no se persisten, no se usan en el reporte) |
| `llm_iterations` (outcome, rejection_layer, rejection_details, tokens, cost_usd, latency_ms) | `backend/generator/storage.py` (`get_run_iterations`) | Embudo por outcome, costo/latencia por candidato estructuralmente válido |
| Audit `llm_audit_json` → `hypothesis_card` | M2, `iterator._iteration_audit_blob` | Etapa *planned* y fingerprints de tesis |
| Audit → `structured_draft.metrics` | M3 | Etapas *schema_ok* / *semantic_ok* |
| Audit → `critic_issues` | M6 | Etapa *critic_ok* |
| Embudo de rechazos | `backend/generator/rejection_funnel.py:41`, `GET /llm/runs/{id}/funnel` (`generator_routes.py:3533`) | Rechazos por capa (reutilizado, no duplicado) |
| Research record (receipts Replay, binding) | M4, `_research_record_for` en `generator_routes.py` | Autoridad SCREENING/VALIDATED/UNKNOWN y último Replay verificable |

Reglas: una etapa sin evidencia de su feature en ninguna iteración se reporta `not_applicable` (nunca 0); datos ausentes son `null`/`unknown`; el reporte no contiene PnL, PF, WR, equity, Sharpe ni drawdown; VALIDATED solo proviene de receipts y la aprobación solo cuenta con `yaml_binding=VERIFIED`. Los endpoints (`GET /api/generator/llm/runs/{run_id}/quality` y `/quality.md`) existen solo si el run persistió `quality_dashboard_v1=true`; si no, responden el 404 por defecto de FastAPI.

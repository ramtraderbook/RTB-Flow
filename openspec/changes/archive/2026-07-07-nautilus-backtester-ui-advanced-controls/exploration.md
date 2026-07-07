## Exploration: Nautilus Backtester UI — Advanced Controls & Fidelity Gates

### Current State

El frontend en `/nautilus` (Fase 4a) ya permite:
- Elegir strategy guardado o pegar YAML inline.
- Validar YAML estructuralmente (`/validate-yaml`).
- Configurar rango de fechas, capital, leverage, slippage y fees.
- Lanzar backtest vía `POST /run` (subprocess `run_backtest_nautilus.py`).
- Poll de estado/progreso y mostrar métricas + equity curve + report.
- Cancelar runs (`DELETE /runs/{id}`).
- Rehydrate de run activo al recargar la página.

El panel usa estado local (`useState`), no Zustand. Los tests existentes son 11 smoke tests en `backend_nautilus/tests/test_api_backtest.py` (sin frontend tests).

### Affected Areas

- `backend_nautilus/api/backtest_routes.py` — necesita extender `RunBody` y el builder de `cmd` para nuevas flags.
- `scripts/run_backtest_nautilus.py` — ya soporta las flags; solo hay que pasarlas desde el API.
- `frontend/src/components/nautilus/NautilusPanel.jsx` — agregar controles avanzados y surfacing de warnings.
- `frontend/src/pages/NautilusPage.jsx` — sin cambios mayores (boundary ya existe).
- `backend_nautilus/tests/test_api_backtest.py` — tests de las nuevas combinaciones de parámetros.
- Posible nuevo endpoint `GET /info` para check de datos disponibles.

### Approaches

1. **Minimal Slice (recomendado)** — Agregar `execution_mode`, `planner_mode`, `max_ticks` e `use_indicator_cache` en una sección "Avanzado" colapsable. Surfacear `validation_status` y `actor_plan.warning` como banners. No tocar Zustand ni backend legacy.
   - Pros: Entra en ~250-350 líneas (frontend + backend + tests). No rompe fidelity. Da control real al usuario sobre lo que ya existe en CLI.
   - Cons: No expone todo el CLI (ej: `--use-catalog`, `--symbol`), pero eso es aceptable para el uso diario.
   - Effort: Low

2. **Full Integration** — Exponer todas las flags del CLI (`--execution-mode`, `--planner-mode`, `--max-ticks`, `--use-catalog`, `--use-nautilus-cache`, `--catalog-dir`, `--verbose`, `--info`). Agregar Zustand slice para historial de runs y configuraciones guardadas.
   - Pros: Paridad completa CLI ↔ UI.
   - Cons: Excede el presupuesto de 400 líneas fácilmente. Aumenta complejidad cognitiva del panel.
   - Effort: High

3. **Proxy Mode** — En vez de exponer flags, que el UI sea un simple launcher que edita un JSON de config y lo envía; el backend lo traduce a CLI args.
   - Pros: Flexible, menos cambios en el frontend si se agregan flags.
   - Cons: Pierde validación inline, requiere más trabajo de diseño de API.
   - Effort: Medium

### Recommendation

**Approach 1 (Minimal Slice)**. El objetivo del usuario es hacer el flujo usable desde la UI sin bloqueos pesados. Las flags más valiosas son:
- `execution_mode` (compat vs native experimental) — permite smoke test de native orders.
- `planner_mode` (strict/warn/compat) — controla si corre con warnings o bloquea.
- `max_ticks` — permite runs rápidos de smoke test.
- `use_indicator_cache` — acelera iteraciones diarias de screening.

El heavy gate de 3 días (30-45 min) DEBE quedar fuera del flujo UI normal. Se representa como un warning estático y un link a docs, no como bloqueo.

### Risks

- **Riesgo de fidelity**: Un usuario puede seleccionar `nautilus_trade_fill` sin entender que no es parity-approved. Se mitiga con banner rojo explícito y requerir `allow_native_experimental`.
- **Riesgo de cache stale**: `use_indicator_cache` puede dar resultados inválidos si el `code_hash` cambió. El backend ya emite warnings; el frontend debe mostrarlos.
- **Riesgo de API safety**: Si el API no valida combinaciones inseguras (ej: native mode sin flag), el CLI crashea. El API debe gatear o al menos pasar el flag correctamente.
- **Riesgo de review budget**: Aunque el slice es pequeño, tests + frontend + backend pueden acercarse a 400 líneas. Se debe medir al planificar tasks.

### Ready for Proposal

**Yes**. El scope es claro: exponer las 4-5 flags más útiles del CLI en la UI con gates visuales, sin tocar backend legacy ni Zustand. Recomiendo pasar a `sdd-propose` o directamente a `sdd-spec` si el usuario acepta el minimal slice.

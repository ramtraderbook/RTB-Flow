## Exploration: nautilus-fidelity-ci-data-provisioning

### Current State

- El workflow `.github/workflows/fidelity-gates.yml` ejecuta `scripts/run_fidelity_gates.py`, que a su vez corre 3 tests de `backend_nautilus/tests/`.
- Todos los tests hardcodean `DATA_DIR = PROJECT_ROOT / "data"`.
- `data/` está en `.gitignore`; por tanto, en CI no hay parquet de aggTrades ni klines ni OI.
- `run_fidelity_gates.py` trata los tests skipped como fallo, por lo que CI falla silenciosamente por falta de datos.
- Los tests que necesitan datos son:
  - `test_no_wall_clock_backtest_paths.py` (replay de 50k filas)
  - `test_actor_planner_parity.py` (replay de 50k filas)
  - `test_determinism_nautilus_fill.py` (replay de 10k filas, 3 ejecuciones nativas)
  - (Fuera del runner por defecto pero listados en el contexto: `test_native_parity.py`, `test_native_event_ledger_consistency.py`)
- La estrategia de diagnóstico `05152026_diagnostic_vwap_tap_fidelity` requiere datos reales de mercado para generar señales y trades; datos sintéticos genéricos probablemente no activarían las condiciones de la estrategia y los gates de determinismo/paridad pasarían trivialmente con 0 trades, sin validar el sistema.

### Affected Areas

- `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py` — necesita aggTrades para el replay acotado.
- `backend_nautilus/tests/test_actor_planner_parity.py` — necesita aggTrades para comparar dependency plan vs full plan.
- `backend_nautilus/tests/test_determinism_nautilus_fill.py` — necesita aggTrades para validar determinismo x3 en modo nativo.
- `backend_nautilus/tests/test_native_parity.py` — necesita aggTrades para reporte de parity nativo vs compat.
- `backend_nautilus/tests/test_native_event_ledger_consistency.py` — necesita aggTrades para consistencia del ledger de eventos.
- `scripts/run_fidelity_gates.py` — runner que falla si faltan datos.
- `.github/workflows/fidelity-gates.yml` — orquesta el runner sin aprovisionar datos.

### Approaches

1. **Fixture mínimo commitado (recomendado)**
   - Truncar el parquet de aggTrades del día `2026-03-10` a las primeras 50k filas (~0,63 MB con compresión zstd).
   - Incluir el parquet de OI del mismo día (~9 KB).
   - Opcional: incluir 1 día de klines_1m (~110 KB) para que los paths de seeding de actores se ejerciten sin warnings.
   - Commitar todo en `backend_nautilus/tests/fixtures/data/btcusdt/{aggTrades,oi_history,klines_1m}/`.
   - Modificar los test files para que, cuando `data/` no exista, usen el fixture dir como fallback.
   - **Pros:** Sin dependencia de red en CI, determinista, muy rápido, tamaño aceptable (<1 MB), cubre los 3 gates por defecto y los 2 adicionales.
   - **Cons:** Requiere actualizar el fixture si cambia el schema del parquet o si se necesita un día/historia distinta para futuros gates.
   - **Effort:** Low.

2. **Descarga en CI + GitHub Cache**
   - Agregar un paso en `.github/workflows/fidelity-gates.yml` que descargue aggTrades + OI + klines del día necesario vía `scripts/download_history.py` o curl directo a Binance Data Vision.
   - Usar `actions/cache` para evitar re-descargas.
   - **Pros:** No se commitean blobs binarios; siempre se usan datos "frescos".
   - **Cons:** Dependencia de red y de disponibilidad de Binance; primera ejecución lenta (~minutos); posibles rate limits o bloqueos de IPs de GitHub Actions; el descargador legacy (`download_history.py`) no descarga klines en modo `precise`, por lo que habría que extenderlo o descargarlos por separado.
   - **Effort:** Medium.

3. **Generación sintética de datos**
   - Crear un script que genere un DataFrame de aggTrades sintético con el schema correcto y una estructura de precio que reproduzca un "tap" de VWAP.
   - **Pros:** Sin blobs binarios, sin red.
   - **Cons:** Muy difícil replicar la estructura de mercado real que activa la estrategia diagnostic; si no genera trades, los gates de determinismo/paridad no validan nada significativo.
   - **Effort:** High (y riesgo de no ser representativo).

4. **Git LFS o Release Asset externo**
   - Subir el fixture a Git LFS o a un release asset y descargarlo en CI.
   - **Pros:** No aumenta el tamaño del repo git.
   - **Cons:** Complejidad extra (LFS no está siempre habilitado); el asset puede desincronizarse; descarga de red aunque controlada.
   - **Effort:** Medium.

### Recommendation

**Adoptar la Opción 1: fixture mínimo commitado.**

Justificación:
- Los experimentos locales demuestran que incluso sin klines los 3 gates por defecto pasan y producen los mismos trades/signals/PnL que con datos completos (para el día 2026-03-10 y la estrategia diagnóstica).
- El fixture completo (aggTrades truncado 50k + OI + 1 día de klines) pesa <1 MB, perfectamente aceptable para git.
- Elimina toda dependencia de red en CI, haciendo los gates rápidos (<30s de test vs potencialmente minutos de descarga).
- Es el cambio más pequeño y menos invasivo.

Para implementar:
1. Crear `backend_nautilus/tests/fixtures/data/btcusdt/aggTrades/2026-03-10.parquet` (truncado a 50k filas).
2. Crear `backend_nautilus/tests/fixtures/data/btcusdt/oi_history/2026-03-10.parquet`.
3. Opcional: crear `backend_nautilus/tests/fixtures/data/btcusdt/klines_1m/2026-03-09.parquet`.
4. Agregar un helper `_resolve_data_dir()` o modificar `DATA_DIR` en los 3-5 test files para que hagan fallback al fixture dir cuando `PROJECT_ROOT / "data"` no exista.
5. Documentar en el fixture un `README.md` con instrucciones de regeneración.
6. No es necesario modificar `.github/workflows/fidelity-gates.yml` si el fallback es automático, aunque se puede agregar un `ls` de verificación opcional.

### Risks

- **Schema drift:** Si cambia el schema de aggTrades/OI, el fixture queda obsoleto. Mitigación: agregar un script `scripts/regenerate_ci_fixtures.py` que reproduzca el truncamiento desde datos locales.
- **Cobertura insuficiente para futuros gates:** Si se agregan gates que necesitan más días o más historia, el fixture de un solo día puede no alcanzar. Mitigación: documentar claramente el alcance del fixture y extenderlo solo cuando un nuevo gate lo requiera.
- **Legal/redistribución de datos de Binance:** Los datos históricos de Binance Data Vision son públicos, pero redistribuir un subconjunto truncado en un repo privado/público tiene bajo riesgo. Si el repo es público, verificar los términos de uso de Binance.
- **Divergencia local vs CI:** El fixture no incluye toda la historia de klines que tiene el entorno local. Aunque los experimentos muestran que los resultados son idénticos para el día/estrategia diagnóstica, no garantiza bit-exactness para otras estrategias. Este riesgo es aceptable porque los gates están acotados a la estrategia diagnóstica.

### Ready for Proposal

**Sí.**

El scope es claro, acotado, y cabe en un único PR (<100 líneas de código + <1 MB de fixtures). No hay incertidumbres técnicas bloqueantes.

---

## Result Contract

| Campo | Valor |
|-------|-------|
| **status** | `explored` |
| **executive_summary** | La forma más pequeña y confiable de provisionar datos para los fidelity gates de Nautilus en CI es commitear un fixture mínimo (~0,7 MB) con aggTrades truncado (50k filas), OI y 1 día de klines, y modificar los test files para que hagan fallback a ese directorio cuando `data/` no existe. Los experimentos locales confirman que todos los gates pasan con este conjunto. |
| **artifacts** | `openspec/changes/nautilus-fidelity-ci-data-provisioning/exploration.md` |
| **next_recommended** | `sdd-propose` para el cambio `nautilus-fidelity-ci-data-provisioning` (scope: fixture mínimo + fallback en tests). |
| **risks** | Schema drift, cobertura futura, redistribución de datos de mercado, divergencia local vs CI para otras estrategias. |
| **skill_resolution** | `sdd-explore` completado; no se requieren skills adicionales. |

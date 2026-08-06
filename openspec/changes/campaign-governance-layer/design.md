# Design: Campaign Governance Layer

Fase SDD: `sdd-design`. Fecha: 2026-08-05. Basado en `proposal.md` (rev. 2,
autoritativa) y `exploration.md` (mismo directorio). Decisiones del owner ya
CERRADAS (no se reabren acá): sizing mapea al modelo existente de % de capital
por convergencia (el motor de señales NO se toca; el contador de skips se
reporta `not_modeled`), cadena de 17 estados desde `IDEA`, ventanas IS/OOS
congeladas al crear la campaña con echo al owner, OOS gastado una vez en
`OOS_PASSED`, symbol fail-closed BTCUSDT-only.

## Technical Approach

Capa aditiva `backend_nautilus/campaign/` con dependencias hacia adentro
(mismo patrón que `backend_nautilus/analysis/wfo/contracts.py:1-13`): un
módulo de contratos stdlib-only, encima el store SQLite síncrono, encima la
máquina de estados, encima los gates de solo-lectura, y en el borde el driver
(único que toca `JobManager`/FastAPI) y el authoring. Nada existente importa
la capa; la capa solo LEE artefactos existentes y solo ESCRIBE sus propias
tablas en `rtbflow.db`. Sin reloj: todo timestamp lo provee el caller
(estrictamente más conservador que `_now_ms()`, exploration.md § F).

## Arquitectura de módulos

```
backend_nautilus/campaign/
├── __init__.py        # vacío (sin re-exports: nadie externo importa la capa)
├── contracts.py       # SOLO stdlib: GateResult, Verdict, GATE_TARGETS
│                      #   (States vive en states.py; StrategyBrief en
│                      #   authoring.py -- ver correccion judgment day
│                      #   round 1, Finding I, mas abajo)
├── schema.py          # SOLO stdlib: DDL (CREATE TABLE IF NOT EXISTS) +
│                      #   *_ADDED_COLUMNS (fuente única, ver D-6)
├── store.py           # sqlite3 síncrono: CampaignStore (CAS, log, OOS looks)
├── machine.py         # transition() / apply_gate_result() / mint()
├── gates/
│   ├── base.py        # Gate protocol + discovery/content-bind helpers
│   ├── backtest_gates.py   # SMOKE, CRIBADO, REPLAY, OOS (parsean metrics.json)
│   ├── analysis_gates.py   # WFO, SENSITIVITY (umbrales), SCENARIOS, LATENCY
│   └── live_gates.py       # APPROVED_FOR_PAPER (+ seams PAPER/TESTNET)
├── authoring.py       # brief → design → YAML + acceptance examples + checkpoint
├── driver.py          # orquestación: JobManager + resolve_nautilus_python()
└── reporting.py       # read path fail-closed + reporte de run
```

**Regla de imports (qué NO puede importar qué):**

| Módulo | Puede importar | PROHIBIDO importar |
|---|---|---|
| `contracts.py`, `schema.py` | stdlib | todo lo demás (incl. sqlite3 en schema: solo strings DDL) |
| `store.py` | stdlib, `contracts`, `schema` | fastapi, aiosqlite, nautilus_trader, `backend/` |
| `machine.py` | `contracts`, `store` | gates, driver, IO de artefactos |
| `gates/*` | `contracts`, `machine`, `backend_nautilus/live/robustness_gate.py` (stdlib-only), `backend_nautilus/analysis/{wfo,scenarios}/contracts.py` | `backend_nautilus/backtest/`, `indicators/`, `signals/`, nautilus_trader |
| `authoring.py` | `contracts`, `machine`, `backend/signals/semantic_validator.py` (standalone, stdlib+yaml — :1-8) | el resto de `backend/` |
| `driver.py` | gates, `machine`, `backend_nautilus/api/_subprocess_job.py` | — (único módulo que ve fastapi/asyncio) |
| `reporting.py` | `contracts`, `store` | gates (no re-ejecuta gates: re-verifica evidencia) |

Esto mantiene la capa aditiva: el corazón (contracts/store/machine) corre
idéntico bajo `.venv-nautilus` (sin aiosqlite/fastapi) y bajo el venv legacy;
revertirla es borrar un paquete que nadie referencia.

## Decisiones de arquitectura

### D-1: Layout por capas con contratos stdlib-only

**Choice**: el layout de arriba, espejo del precedente `analysis/`
("dependencias hacia adentro", `wfo/contracts.py:5-7`).
**Alternatives**: (a) un solo `campaign.py` monolítico; (b) meter el store en
`backend/storage/database.py` y la lógica en Nautilus.
**Rationale**: (a) mezclaría IO, subprocess y lógica pura y haría imposible
testear la máquina sin venv completo; (b) partiría la capa entre dos motores y
el driver (que corre bajo `.venv-nautilus` via CLIs) no podría usar aiosqlite
(no instalado ahí — precedente `nautilus_batch_worker.py:49-57`).

### D-2: Máquina de estados — orden de guards y CAS

`machine.transition(store, *, campaign_id, candidate_id, from_state, to_state,
ts_ms, actor, reason)` — camino genérico, permitido SOLO para
`to_state ∈ {GENERATED, CANDIDATE_REJECTED}` (ver D-3). Orden de guards
(precedencia ESTABLE, cada uno con su error propio):

| # | Guard | Error |
|---|---|---|
| G1 | La campaña existe | `CampaignNotFound` |
| G2 | El candidato existe Y pertenece a la campaña | `CandidateNotFound` |
| G3 | Arista legal: `to_state` es sucesor de `from_state` en `TRANSITIONS` (cadena lineal de 17 + `no-terminal → CANDIDATE_REJECTED`) | `IllegalTransition` |
| G4 | Ownership: `to_state` no es gate-owned para este entrypoint | `GateOwnershipError` |
| G5 | Precondiciones específicas del target (ej. `MINTED` ⇒ `owner_approval_ts_ms` presente; ver D-4 para OOS) | `PreconditionFailed` (subclases: `OwnerApprovalMissing`, `OosAlreadySpentError`, …) |
| G6 | CAS UPDATE atómico (abajo); `rowcount != 1` | `StaleStateError` |

**Justificación del orden**: identidad antes que legalidad (no se razona una
arista sobre una fila fantasma); legalidad antes que ownership (una arista
ilegal con "credenciales" válidas sigue siendo ilegal — el error de ownership
nunca debe enmascarar una arista ilegal); ownership antes que precondiciones
(llamar el camino genérico hacia un estado gate-owned falla SIEMPRE igual,
independiente de si las precondiciones se cumplen — impide sondear el estado
interno); CAS al final porque es el único check con carrera y debe ser
atómico con la escritura.

**Forma del CAS** (mecánica nueva — no existe patrón CAS en el repo,
exploration.md § C):

```sql
BEGIN IMMEDIATE;
UPDATE campaign_candidates
   SET state = :to_state, updated_at_ms = :ts_ms
 WHERE candidate_id = :cid AND campaign_id = :camp AND state = :from_state;
-- rowcount != 1 → ROLLBACK + raise StaleStateError (nunca overwrite silencioso)
INSERT INTO campaign_transitions (campaign_id, candidate_id, from_state,
    to_state, ts_ms, actor, reason, gate_result_id) VALUES (...);
COMMIT;
```

`BEGIN IMMEDIATE` toma el write-lock al inicio (evita el deadlock de upgrade
read→write bajo WAL con dos escritores). El append al `transition_log`
comparte la transacción: o quedan ambos o ninguno. El módulo jamás llama
`time.time()` — `ts_ms` viene del caller; mismo input ⇒ log bit-idéntico.

### D-3: Ownership de estados gate-owned — entrypoint fusionado, no token

**Choice**: los estados gate-owned (todos salvo `IDEA`, `GENERATED`,
`CANDIDATE_REJECTED`; `MINTED` tiene su entrypoint propio `mint()`) solo se
alcanzan por `machine.apply_gate_result(store, gate_result, *, ts_ms)`, que en
UNA transacción: (1) INSERTa la fila de `campaign_gate_results` (evidencia:
verdict + artifact_sha256 + details), (2) ejecuta el CAS hacia el estado que
el `gate_id` tiene declarado en el mapa estático `GATE_TARGETS`
(`contracts.py`), (3) linkea `transition.gate_result_id`. El `transition()`
público no tiene NINGÚN parámetro que permita alcanzar esos estados —
`GateOwnershipError` incondicional en G4.
**Alternatives**: (a) lista de refusal en `transition()` + writer privado
`_transition_from_gate()` que cada gate importa; (b) capability token — una
clase `_GateToken` construible solo por el gate y verificada en `transition()`.
**Rationale**: (a) y (b) son convencionales, no estructurales: en Python
cualquier caller importa el privado o construye el token. El entrypoint
fusionado es estructuralmente más duro que (a)/(b) dentro de la superficie
pública de `machine.py`: no existe firma pública en ESE módulo que produzca
el estado sin persistir la evidencia en la misma transacción.

**Límite honesto (corrección judgment day round 1, Finding G — la redacción
previa sobre-vendía este límite):** la garantía descrita arriba vale
estrictamente en la superficie pública de `machine.py`, NO en todo el árbol
de módulos. `store.py` es una capa interna privilegiada: sus métodos
transaccionales (`apply_gate_evidence_and_transition`, `mint_candidate`, y ya
desde antes `compare_and_swap_transition`) aceptan un `to_state` provisto por
el CALLER y no corren G1–G5 — son el primitivo de bajo nivel sobre el que
`machine.py` construye esas garantías, no un segundo guardián independiente.
Un caller que importe `CampaignStore` directamente (en vez de pasar por
`machine.py`) puede alcanzar cualquier estado gate-owned sin evidencia y sin
validar legalidad de arista; ningún cambio de código en este slice cierra esa
puerta — el compromiso arquitectónico es que ningún caller de este repo lo
haga (todos los entrypoints reales pasan por `machine.py`), no que `store.py`
lo impida por construcción. Por eso "bypassearlo exige editar `machine.py`"
solo es cierto para callers que ya respetan esa capa como frontera; llamar
`store.py` distinto SÍ alcanza el mismo poder, sin editar nada. Backstop de lectura:
`reporting.py` se rehúsa a renderizar (`ReportIntegrityError`) un estado
gate-owned sin fila de `campaign_gate_results` linkeada, o cuyo verdict
re-derivado de `details_json` + umbrales configurados no coincida con el
verdict almacenado (detección de desacuerdo del proposal).

Mapeo de verdict en `apply_gate_result`: `PASS` ⇒ avanza; `FAIL` ⇒ CAS a
`CANDIDATE_REJECTED` (con evidencia); `INCONCLUSIVE`/`ENGINE_ERROR` ⇒ SIN
transición — la fila de evidencia se persiste igual (auditoría) pero no
consume presupuesto ni rechaza.

### D-4: OOS de una sola mirada — reveal/consume derivado de filas

**Choice**: tabla `campaign_oos_looks` con `campaign_id` como PRIMARY KEY
(una mirada por CAMPAÑA, no por candidato — iterar candidatos contra el mismo
OOS sería overfittear la ventana reservada; un segundo candidato de la misma
campaña recibe `OosAlreadySpentError` y el owner debe abrir campaña nueva con
OOS nuevo). Semántica en dos fases, ambas derivadas de datos, nunca de flags:

- **Reveal = leer**: el ÚNICO accessor que devuelve `(oos_from, oos_to)` es
  `store.reveal_oos_window(campaign_id, candidate_id, yaml_sha256, ts_ms)`,
  que INSERTa la fila como efecto colateral de leer (leer = revelar,
  atómico vía la PK: el segundo INSERT da `IntegrityError` ⇒
  `OosAlreadySpentError`, salvo retry legítimo abajo). No existe API para
  conocer las fechas OOS sin dejar rastro. Los gates in-sample solo ven
  `store.get_in_sample_window()`.
- **Consume = verdict bound**: `verdict` nace NULL; el gate OOS lo bindea
  one-shot: `UPDATE campaign_oos_looks SET verdict=?, gate_result_id=?
  WHERE campaign_id=? AND verdict IS NULL` — `rowcount != 1` ⇒ ya consumido.
- **ENGINE_ERROR no quema la mirada** (regla del proposal): deja `verdict`
  NULL; `reveal` permite retry SOLO si la fila existente matchea el MISMO
  `candidate_id` + MISMO `yaml_sha256` minteado (un retry jamás puede seguir
  a un cambio de YAML). La revelación de fechas a un subprocess que abortó
  sin métricas no filtra información al candidato congelado.

Guard estructural adicional: todo gate de backtest in-sample (SMOKE, CRIBADO,
REPLAY, WFO, SENSITIVITY, SCENARIOS) valida vía
`store.assert_window_is_in_sample(campaign_id, from, to)` que la ventana del
artefacto no solape `[oos_from, oos_to]` ⇒ `WindowOverlapsReservedOos`.
Bypassear cualquiera de estas piezas requiere editar `store.py`.
**Alternatives**: columna booleana `oos_spent` (rechazada: estado almacenado
puede driftear de la evidencia; la existencia de fila no); mirada por
candidato (rechazada: multiplica miradas al mismo OOS = anti-overfitting roto).

### D-5: Interfaz uniforme de gate

```python
# contracts.py (stdlib-only)
class Verdict(str, Enum):
    PASS = "PASS"; FAIL = "FAIL"
    INCONCLUSIVE = "INCONCLUSIVE"; ENGINE_ERROR = "ENGINE_ERROR"

@dataclass(frozen=True)
class GateResult:
    gate_id: str; campaign_id: str; candidate_id: str
    verdict: Verdict
    artifact_path: str | None; artifact_sha256: str | None
    details: dict          # agregados EXACTOS de los que se derivó el verdict
    produced_at_ms: int    # provisto por el caller

class Gate(Protocol):
    gate_id: str           # clave de GATE_TARGETS → estado destino
    def evaluate(self, ctx: GateContext) -> GateResult: ...  # SOLO lectura
```

**ENGINE_ERROR vs candidato**: dos CLIs no tienen exit code de veredicto
(`run_backtest_nautilus.py` siempre 0 — exploration § B, :3389;
`run_robustness.py` 0/1 sin semántica). Regla uniforme (espejo del watcher
`_subprocess_job.py:296-306`): artefacto presente y parseable con campo de
veredicto ⇒ veredicto del CANDIDATO, sin importar el exit code; artefacto
ausente/corrupto o exit ∈ {2 args, 5 abort} ⇒ `ENGINE_ERROR`.

**Discovery**: mismo enfoque que `robustness_gate.py::check_robustness_receipt`
(:255-264 — glob bajo `results_root` como pre-filtro, autoridad = match EXACTO
del campo `meta`, content-bind sha256, frescura por `meta.generated_at`
fail-closed sin fallback a mtime), NO un segundo mecanismo. Diferencia
deliberada: post-`MINTED` el bind es contra `campaign_candidates.yaml_sha256`
(el hash MINTEADO), no contra "el archivo actual" — reusa el mismo campo
`meta.strategy_yaml_sha256` que ya estampan los CLIs. El gate
`APPROVED_FOR_PAPER` invoca DIRECTO `check_robustness_receipt` (y el espejo
del latency receipt), nunca una copia — mismo enforcement que
`run_live_nautilus.py` Step 2b/2c.

**Umbrales SENSITIVITY** (Phase 7, calibración del seam — CERRADO):
`SensitivityThresholds` (dataclass frozen SIN default — `dsr_min`). DSR es
el ÚNICO criterio de gating, alineado con `DSR_MIN=0.6` de
`frontend/src/utils/robustnessVerdict.ts::verdict()` — la política que el
owner YA calibró y shippeó para el mismo propósito (Paso 6 Robustness UI,
tras el root fix H4 que sacó PBO del veredicto por completo). No es un
número nuevo inventado para este gate; un test dedicado
(`backend_nautilus/tests/test_campaign_sensitivity_dsr_threshold.py`) parsea
el fuente TS y falla si algún día diverge. `dsr_min=None` ⇒
`ThresholdsNotConfigured` (el gate se rehúsa a correr; el caller sigue
teniendo que declarar el valor explícitamente). Bootstrap CI / Monte Carlo
p-value / PBO se degradaron de "criterio" a "diagnóstico" — se siguen
registrando en `GateResult.details` (evidencia que el reporte/UI ya
muestran) pero NUNCA gatean: PBO es `single_config_diagnostic` (no apto
para gating, `stats/pbo.py`), el bootstrap CI es anti-conservador
(resampling i.i.d. destruye autocorrelación, `stats/bootstrap.py` G3), y el
Monte Carlo p-value permuta orden no valores (el Sharpe es invariante al
orden, `stats/montecarlo.py`).
**PAPER** (Phase 9, Task 9.2 — CERRADO, endurecido en judgment day round 1):
`PaperParityGate` implementa la paridad estructural documentada en
`docs/STRATEGY_PROMOTION_WORKFLOW.md` (trade_count/dirección/exit_reason
exactos, ventana de bar ±1, PnL/timestamps nunca comparados), reusando el
comparador `bar_index`/`BAR_WINDOW_TOLERANCE`/`NS_THRESHOLD` de
`campaign/gates/bar_window.py` — un módulo de PRODUCCIÓN dentro del propio
paquete `campaign/gates/`, importado a nivel de módulo (no lazy) tanto por
`PaperParityGate` como por `test_paper_parity.py` (su gemelo CI-cubierto).
Antes de judgment day round 1 el gate hacía un import lazy en runtime de
`backend_nautilus.tests.test_paper_parity` para reusar esa misma lógica —
eso hacía de `pytest` una dependencia runtime del camino de promoción,
mutaba `sys.path` globalmente al importarse, y dejaba el gate a un rename
de archivo de test de distancia de un `ImportError` sin manejar escapando
`evaluate()`. El comparador fue MOVIDO (nunca forkeado) a `bar_window.py`
para cerrar ese hueco — ver el docstring propio de ese módulo.

El gate además solo acepta evidencia COMPARABLE, nunca evidencia cruda:
- filtra el lado LIVE a trades `status == "CLOSED"` (excluye posiciones
  `OPEN` al detener la sesión y filas `ABANDONED_ON_RESTART`, que nunca
  aparecen en un replay continuo);
- se rehúsa (`INCONCLUSIVE`) si `trade_history` está en/sobre el cap de
  `_LIVE_TRADE_HISTORY_CAP` (espejo de `_PublisherThread._MAX_TRADE_HISTORY`
  en `scripts/run_live_nautilus.py`) — evidencia truncada, no comparable;
- se rehúsa (`INCONCLUSIVE`) si el snapshot no tiene `status == "offline"`
  — una captura a mitad de sesión no es comparable contra un replay de
  ventana completa;
- cero trades CLOSED en ambos lados es `INCONCLUSIVE`, nunca `PASS`
  (mismo precedente que `SmokeGate` para "cero trades no es evidencia");
- bindea la ventana declarada por el replay (`metrics.json["date_from"/
  "date_to"]`) contra el `entry_time` de cada trade CLOSED del lado live —
  si algún trade cae fuera de esa ventana, o no hay trades CLOSED con que
  anclarla, se rehúsa (`INCONCLUSIVE`) en vez de comparar a ciegas;
- exige que el lado replay sea la corrida FIEL (`result_class ==
  RESULT_CLASS_VALIDATED`, reusado de `backtest_gates.py`) — un replay
  `compat_fixed_slippage` (baseline/debug) nunca es evidencia válida de
  paper parity.

Content-bind incondicional solo del lado REPLAY (`metrics.json` —
`assert_content_bound`, mismo helper que el resto del paquete); el lado
LIVE (`snapshot.json`) no estampa `strategy_yaml_sha256` hoy
(`_PublisherThread._build_snapshot`/`_save_state` — gap disclosed, no
inventado, `details["live_content_bound"]` siempre `False`).
`INCONCLUSIVE` (no `ENGINE_ERROR`) para evidencia ausente/mal formada/
incomparable en cualquiera de los checks de arriba, `FAIL` para
divergencia estructural genuina sobre evidencia completa y comparable,
`PASS` solo si ambos lados tienen al menos un trade y coinciden trade a
trade. Consecuencia operativa (Finding E, judgment day round 2): como el
campo `status` del lado live es nuevo en este branch, cualquier
`snapshot.json` producido ANTES de esta implementación no tiene `status`
per-trade, así que TODO su `trade_history` queda filtrado y el gate
devuelve `INCONCLUSIVE` — sesiones paper históricas nunca pueden servir de
evidencia `PAPER_PASSED`, el operador debe correr sesiones frescas. Es la
dirección fail-closed correcta (nunca un `PASS`/`FAIL` falso), pero es una
sorpresa operativa real, no un bug, si alguien la pisa sin saberlo.

**TESTNET** (contrato sigue abierto, razón re-auditada): `TestnetEvidenceGate`
levanta `GateContractNotDefined`
(fail-closed) porque la señal automatizada es repo-level y
`mainnet_evidence.json` no tiene identidad de estrategia (ver Open
Questions) — la máquina y P1–P4 no dependen de ello.

### D-6: Persistencia — schema y concurrencia dual-path

DDL una sola vez en `campaign/schema.py` (strings stdlib), ejecutado
idempotentemente por AMBOS lados: `backend/storage/database.py::_create_tables`
(:272-288, aiosqlite — se agregan los statements a la lista + reconcile) y
`CampaignStore.ensure_schema()` (sqlite3 síncrono, para tests/CLIs sin
backend). El import `backend/` → módulo stdlib-only de `backend_nautilus/` ya
tiene precedente (`generator_routes.py` → `robustness_gate.py`). Maps
`CAMPAIGN_*_ADDED_COLUMNS` nacen vacíos, misma convención de drift-guard que
`SIGNAL_HISTORY_ADDED_COLUMNS` (`database.py:74-90`).

```sql
CREATE TABLE IF NOT EXISTS campaigns (
    campaign_id TEXT PRIMARY KEY,
    created_at_ms INTEGER NOT NULL,
    symbol TEXT NOT NULL,               -- validado fail-closed en contracts
    brief_json TEXT NOT NULL,           -- StrategyBrief, 8 secciones
    is_from TEXT NOT NULL, is_to TEXT NOT NULL,
    oos_from TEXT NOT NULL, oos_to TEXT NOT NULL,  -- congeladas al crear
    status TEXT NOT NULL DEFAULT 'active'
);
CREATE TABLE IF NOT EXISTS campaign_candidates (
    candidate_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    state TEXT NOT NULL,                -- cadena 17 + CANDIDATE_REJECTED
    yaml_path TEXT, yaml_sha256 TEXT,   -- sha estampado en mint(), inmutable
    design_json TEXT, params_json TEXT, -- design_json: sin tipo StrategyDesign
                                          -- concreto en el codigo (ver D-7 paso 2,
                                          -- correccion round 1 Finding I); params_json:
                                          -- rango+step inferidos
    acceptance_examples_sha256 TEXT,
    owner_approval_ts_ms INTEGER,       -- checkpoint pre-MINTED
    created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_transitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
    from_state TEXT NOT NULL, to_state TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,             -- SIEMPRE provisto por el caller
    actor TEXT NOT NULL,                -- 'gate:<gate_id>' | 'owner' | 'driver'
    reason TEXT, gate_result_id INTEGER
);
CREATE TABLE IF NOT EXISTS campaign_gate_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
    gate_id TEXT NOT NULL, verdict TEXT NOT NULL,
    artifact_path TEXT, artifact_sha256 TEXT,
    details_json TEXT NOT NULL, produced_at_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_oos_looks (
    campaign_id TEXT PRIMARY KEY,       -- PK == una mirada por campaña
    candidate_id TEXT NOT NULL, yaml_sha256 TEXT NOT NULL,
    revealed_at_ms INTEGER NOT NULL,
    verdict TEXT, gate_result_id INTEGER  -- NULL hasta el bind one-shot
);
```

**Concurrencia**: los dos paths de acceso (aiosqlite en `backend/`, sqlite3
síncrono bajo `.venv-nautilus`) ya conviven sobre `rtbflow.db` con WAL
(`database.py:268`; `nautilus_batch_worker.py:52-57` con
`busy_timeout=10000`). `CampaignStore` replica `_open_db` exacto (WAL +
busy_timeout + row_factory). Bajo WAL los escritores serializan en el único
write-lock: el segundo escritor espera hasta `busy_timeout`; al proceder, su
CAS `WHERE state=?` ve el estado ya commiteado ⇒ `rowcount 0` ⇒
`StaleStateError` ruidoso (nunca lost-update). Si el timeout expira,
`sqlite3.OperationalError` se mapea a `StoreBusyError` — jamás silencioso.
Test P1 obligatorio con ambos paths sobre la misma DB temporal.

### D-7: Authoring — brief → design → YAML

Flujo (todos los pasos persisten en las tablas; identificadores en inglés):

1. `authoring.create_campaign(brief: StrategyBrief, ts_ms) -> CampaignEcho` —
   `StrategyBrief.validate()` rechaza `UnsupportedSymbolError` (contra
   `SUPPORTED_SYMBOLS = frozenset({"BTCUSDT"})`) e `InvalidWindowsError`
   (solape/orden IS-OOS). El echo devuelve AMBAS ventanas congeladas
   (confirmación al owner). Candidato nace `IDEA`.
2. `GENERATED`: el asistente autorea el diseño (tesis, indicadores + keys
   del registry, mapping de condiciones, parámetros dados o inferidos
   rango+step) directamente como YAML en `backend/signals/strategies/` +
   `acceptance_examples.json` al lado. **Corrección judgment day round 1,
   Finding I**: no existe ningún tipo `StrategyDesign` concreto en el
   código — la referencia original de este documento era aspiracional; el
   asistente autorea el YAML de texto directamente desde el brief, sin un
   dataclass estructurado intermedio. Transición genérica (no gate-owned).
   **Honestidad, misma Finding I**: en este slice, ningún código persiste
   `yaml_path`/`yaml_sha256`/`design_json` en el momento de esta
   transición — esas columnas solo se escriben en `MINTED` (`machine.
   mint()`). Un candidato PUEDE alcanzar `GENERATED` sin que exista
   evidencia verificable en la fila de que el YAML/`acceptance_examples.
   json` realmente se generaron; el estado se ve gobernado pero, hasta que
   un slice futuro grabe esa evidencia en `GENERATED`, es pure confianza
   de proceso (el YAML SÍ se content-bindea recién en `MINTED` vía sha256,
   y `SEMANTIC_VERIFIED` SÍ exige `acceptance_examples.json` con su propio
   hash — pero nada ata esos artefactos a la fila en el momento exacto de
   `GENERATED`). Deliberadamente NO implementado en el round de fixes de
   judgment day (cambiaría el entrypoint genérico `transition()` compartido
   por ambos targets permitidos, con impacto en tests fuera del alcance
   confirmado) — queda como deuda documentada, no como comportamiento
   oculto.
3. `STATIC_VALIDATED`: `StaticValidationGate` invoca el validador EXISTENTE
   R01-R08+RA01 (`backend/signals/semantic_validator.py`, standalone :1-8) +
   el sintáctico. Errores ⇒ FAIL.
4. `SMOKE_PASSED`: replay corto (`run_backtest_nautilus.py`, ventana mínima
   DENTRO de IS). El gate verifica: carga OK, toda key de indicador
   referenciada resuelta, `total_evaluations >= 1` en el artefacto. El
   `details_json` OMITE todo campo de PnL/WR (el no-claim de performance es
   estructural, no disciplinario).
5. `SEMANTIC_VERIFIED` — contrato NUEVO `acceptance_examples.json`:
   `{schema_version, examples: [{example_id, description, window ⊂ IS,
   expectation ∈ {signal_emitted, no_signal}, side?, count_min?, count_max?}]}`.
   El gate corre un replay por ventana de ejemplo y compara señales emitidas
   contra expectativas. Cero ejemplos ⇒ FAIL (sin ejemplos no hay
   verificación). Sha256 del archivo → `acceptance_examples_sha256`.
6. Checkpoint: `authoring.approve_parameters(candidate_id, ts_ms)` registra
   `owner_approval_ts_ms`. `machine.mint(candidate_id, ts_ms)` — precondición
   G5 `OwnerApprovalMissing` si falta — computa sha256 de los bytes del YAML,
   estampa `yaml_sha256` y transiciona a `MINTED` en una transacción. Todo
   gate downstream bindea contra ese hash.

El reporte de run (`reporting.py`) emite: campaign_id + la ventana
in-sample, EL ESTADO (nunca las fechas) de la ventana OOS reservada
(`"reserved"`/`"revealed"`/`"consumed"`), métricas IS,
`unsatisfiable_risk_skips: "not_modeled"` (constante literal — nunca un `0`
fabricado), parámetros inferidos para aprobación, candidate_id.

**Corrección, judgment day round de fix — Finding A (BLOCKER/CRITICAL):**
el párrafo original de esta sección decía "ambas ventanas", y una lectura
literal de eso se usó (incorrectamente) para justificar que el reporte de
run sirviera `oos_from`/`oos_to` por HTTP sin ningún reveal registrado. Esa
instrucción se refería EXCLUSIVAMENTE al echo de creación de campaña
(`authoring.create_campaign` → `CampaignEcho`, paso 1 de arriba) — confirmar
al owner las fechas que ÉL MISMO declaró en su brief no revela nada nuevo.
Nunca fue licencia para que una superficie de lectura general y persistente
sirviera las fechas reservadas a cualquier caller en cualquier momento. La
spec `campaign-oos-onelook` ("Reveal Is Reading, And Reading Is The Only Way
To Consume The Look's Existence" / "No accessor can return the dates
without a trace") es la que gana ante cualquier ambigüedad: `store.
reveal_oos_window` sigue siendo el ÚNICO accessor capaz de devolver
`(oos_from, oos_to)`, y el único que deja rastro del reveal.

### D-8: Driver — reusar JobManager, persistir en tablas propias

`driver.py::CampaignDriver` corre del lado backend (asyncio) y spawnea CLIs
con el `JobManager` EXISTENTE (`_subprocess_job.py`) + 
`resolve_nautilus_python()` — instancia propia (`job_id_prefix="campaign"`,
scratch propio; los feeds nunca se comparten, :22-25). Hereda gratis:
watcher strong-ref, single-flight 409, prune, y el guard runtime
anti-`--use-nautilus-cache` (:249-253) — que aplica a todo comando de REPLAY /
WFO / SCENARIOS / OOS; el ÚNICO comando que legítimamente lleva cache es el
del gate CRIBADO (cuyo verdict ignora PnL/WR por construcción: el gate solo
lee `entry_times`/señales y `result_class=SCREENING`). El job store en memoria
queda como status efímero de UI; el resultado durable SIEMPRE va a
`campaign_gate_results` vía `apply_gate_result`.

**Resumabilidad**: al reiniciar, `driver.resume(campaign_id)` lee el estado
persistido (autoritativo) de `campaign_candidates`; los jobs in-flight
perdidos (store en memoria, `_subprocess_job.py:405-410`) se tratan como
"gate nunca corrió" y se relanzan — EXCEPTO el gate OOS: primero consulta
`campaign_oos_looks`; verdict bindeado ⇒ jamás relanza; fila revelada con
verdict NULL y candidate+sha matcheando ⇒ retry de la MISMA mirada (D-4). Como
reveal/consume viven en la DB, un restart no puede re-gastar el OOS por
construcción.

### D-9: Tests — suites separadas por venv

Ver tabla de Testing Strategy. Espejo de los modelos existentes:
`test_scenarios_cli_exit_codes.py` (carga por `importlib.util`, sin
subprocess), `test_scenarios_report_verdict.py` (matemática de veredicto),
`test_robustness_receipt_gate.py` (lógica de gate) — exploration § G.

## Data Flow

Transición gate-driven (secuencia, regla design de `openspec/config.yaml`):

```
driver                JobManager           gate.evaluate        machine.apply_gate_result      store (rtbflow.db)
  │ spawn(cli,args) ──────▶│ Popen CLI                                                          │
  │ ◀── watcher done ──────│ (artefacto en results/)                                            │
  │ evaluate(ctx) ───────────────────────────▶│ glob+meta match                                 │
  │                                           │ sha256 vs yaml_sha256 MINTEADO                  │
  │                                           │ parse verdict / ENGINE_ERROR                    │
  │ ◀── GateResult ───────────────────────────│                                                 │
  │ apply_gate_result(gr, ts_ms) ─────────────────────────────────▶│ BEGIN IMMEDIATE            │
  │                                                                │ INSERT gate_results ──────▶│
  │                                                                │ CAS UPDATE state ─────────▶│  rowcount!=1 ⇒ StaleStateError
  │                                                                │ INSERT transition_log ────▶│
  │                                                                │ COMMIT ───────────────────▶│
```

Gate OOS (una mirada):

```
driver ── reveal_oos_window(camp,cand,sha,ts) ──▶ store: INSERT oos_looks (PK) ── IntegrityError ⇒ OosAlreadySpentError
  │ ◀── (oos_from, oos_to) ── única API que devuelve las fechas
  │ spawn replay OOS ─▶ … ─▶ gate.evaluate ─▶ verdict candidato
  │ apply_gate_result + UPDATE oos_looks SET verdict WHERE verdict IS NULL  (rowcount!=1 ⇒ ya consumido)
  └─ ENGINE_ERROR ⇒ verdict queda NULL ⇒ retry solo mismo cand+sha
```

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/campaign/{__init__,contracts,schema,store,machine,authoring,driver,reporting}.py` | Create | Capa completa (D-1) |
| `backend_nautilus/campaign/gates/{__init__,base,backtest_gates,analysis_gates,live_gates}.py` | Create | Gates de solo-lectura (D-5) |
| `backend/storage/database.py` | Modify (aditivo) | Ejecutar DDL de `campaign/schema.py` en `_create_tables` + reconcile vacío (D-6) |
| `backend_nautilus/tests/test_campaign_*.py` | Create | Suite `.venv-nautilus` (abajo) |
| `backend/tests/test_campaign_schema_migration.py` | Create | Migración aiosqlite + CAS dual-path |
| `CLAUDE.md` | Modify | Corrección fila Paso 6 (gate 6C en `generator_routes.py` SHIPPEADO, ~:1673-1713) |

## Testing Strategy

| Suite / archivo | Qué prueba | Approach |
|---|---|---|
| `backend_nautilus/tests/test_campaign_machine.py` | Orden de guards G1–G6 (un error class por guard, precedencia estable), refusal de estados gate-owned por el camino genérico, precondición `mint()` | Unit puro, DB temporal |
| `backend_nautilus/tests/test_campaign_store_cas.py` | Dos conexiones sqlite3 compitiendo el CAS bajo WAL: el perdedor recibe `StaleStateError`; timeout ⇒ `StoreBusyError` | Integración sobre archivo temporal |
| `backend_nautilus/tests/test_campaign_oos_one_look.py` | reveal=insert PK, segundo look refused, retry solo mismo cand+sha con verdict NULL, bind one-shot, `WindowOverlapsReservedOos` en gates IS | Unit + integración |
| `backend_nautilus/tests/test_campaign_gate_verdicts.py` | Mapeo artefacto→verdict por fixture (presente/ausente/corrupto, exit 0/1/2/3/4/5), ENGINE_ERROR nunca rechaza, content-bind contra hash minteado, CRIBADO ignora PnL | Espejo de `test_scenarios_report_verdict.py` |
| `backend_nautilus/tests/test_campaign_determinism.py` | Misma secuencia scriptada de llamadas con mismos `ts_ms` ⇒ dump de `campaign_transitions` byte-idéntico entre dos runs | Espíritu de `test_backtest_determinism.py` |
| `backend_nautilus/tests/test_campaign_authoring.py` | Symbol fail-closed (EURUSD rechazado), ventanas inválidas, echo de ventanas, acceptance-examples contract (cero ejemplos ⇒ FAIL) | Unit |
| `backend/tests/test_campaign_schema_migration.py` | `database.py` crea tablas vía aiosqlite; fresh-vs-migrated no driftean (espejo `test_migrated_legacy_matches_fresh_schema`); CAS con un writer aiosqlite y uno sqlite3 | pytest default scope |

Invocación: `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_campaign_*.py`
+ `pytest` (legacy) — ambas deben quedar verdes (success criteria del proposal).

## Threat Matrix

| Boundary | Applicability | Design response / RED test |
|---|---|---|
| Documentation-like paths | N/A — no se clasifican ni ejecutan archivos por extensión | — |
| Git repository selection | N/A — la capa no ejecuta git | — |
| Commit state | N/A — sin automatización VCS | — |
| Push state | N/A — sin automatización VCS | — |
| PR commands | N/A — sin automatización PR | — |
| Subprocess spawn (fuera de la tabla base, aplicable) | Applicable — el driver compone argv de CLIs pesados | Reusar `JobManager.spawn` (guard runtime anti-cache :249-253 heredado); RED test: todo comando de gate ≠ CRIBADO que contenga `--use-nautilus-cache` ⇒ `RuntimeError` antes de Popen |

## Migration / Rollout

Sin migración de datos. Rollout por slices P1–P5 del proposal (≤400 líneas
c/u): P1 contracts+schema+store+machine+tests · P2 authoring · P3 gates ·
P4 driver · P5 reporting/API + fix doc. **Rollback**: revertir los commits del
paquete (nadie lo importa — verificable por grep), revertir el toque aditivo
de `database.py`; las tablas quedan huérfanas e inertes (sin down-migrations,
convención del repo; `DROP TABLE` manual opcional); los YAML autoreados quedan
como archivos normales; la corrección de CLAUDE.md se conserva (es verdadera
con o sin la capa).

## Open Questions

- [x] Valor concreto de `SensitivityThresholds.dsr_min` — CERRADO en
      Phase 7: alineado con `DSR_MIN=0.6` de `robustnessVerdict.ts` (política
      ya calibrada y shippeada por el owner para el mismo propósito, no un
      número nuevo). DSR es el único criterio de gating; bootstrap CI/MC
      p-value/PBO quedaron como diagnósticos sin umbral. El seam sigue
      fail-closed (`ThresholdsNotConfigured`) cuando `dsr_min` está ausente.
- [x] Forma exacta de consumo de `PAPER_PASSED` — CERRADO en Phase 9 (Task
      9.2), endurecido en judgment day round 1:
      `docs/STRATEGY_PROMOTION_WORKFLOW.md` § "Replay the capture
      (paper/replay parity gate)" ya define el criterio (paridad
      ESTRUCTURAL a granularidad de bar: `trade_count`/dirección/
      `exit_reason` EXACTOS, ventana de bar ±1, PnL/timestamps NUNCA
      comparados), CI-cubierto por `test_paper_parity.py`.
      `PaperParityGate` (`campaign/gates/live_gates.py`) implementa ese
      contrato reusando `bar_index`/`BAR_WINDOW_TOLERANCE`/`NS_THRESHOLD`
      de `campaign/gates/bar_window.py` — un módulo de PRODUCCIÓN dentro
      del propio paquete, importado a nivel de MÓDULO por ambos lados
      (`PaperParityGate` y `test_paper_parity.py`). Judgment day round 1
      movió el comparador desde `test_paper_parity.py` a este módulo
      nuevo precisamente para eliminar el import lazy en runtime de un
      módulo de test que hacía de `pytest` una dependencia runtime del
      camino de promoción — ver el docstring de `bar_window.py` y el
      resumen completo más arriba (sección "PAPER"). El gate solo acepta
      evidencia COMPARABLE: filtra el lado live a `status == "CLOSED"`,
      se rehúsa ante `trade_history` cap-truncado o un snapshot que no
      esté `status == "offline"`, se rehúsa si cero trades CLOSED existen
      en ambos lados, bindea la ventana declarada del replay contra el
      `entry_time` de cada trade live, y exige `result_class ==
      RESULT_CLASS_VALIDATED` (la corrida fiel, nunca compat) del lado
      replay. Content-bind incondicional solo del lado REPLAY
      (`metrics.json` — el lado LIVE, `snapshot.json`, no estampa
      `strategy_yaml_sha256` hoy, gap disclosed, no inventado).
      `INCONCLUSIVE` (no `ENGINE_ERROR`) para evidencia ausente/mal
      formada/incomparable, `FAIL` para divergencia estructural genuina
      sobre evidencia completa. Consecuencia operativa: `snapshot.json`
      producidos antes de esta implementación no tienen `status`
      per-trade, así que sesiones paper históricas no pueden servir de
      evidencia — hace falta correr sesiones frescas (fail-closed
      esperado, no un bug).
- [ ] `TESTNET_PASSED` — sigue ABIERTO, pero la razón fue re-auditada en
      Phase 9 (Task 9.3) y ya NO es "nunca se auditó": la señal automatizada
      promotion-blocking (`nautilus-testnet-smoke-gate`,
      `pytest -m nautilus_testnet_smoke`) es REPO-LEVEL, no per-candidato
      (`docs/STRATEGY_PROMOTION_WORKFLOW.md` § "Step 4 — Testnet": corre bajo
      `TESTNET_EXEC_DRY_RUN=true` forzado y prueba wiring seguro, nunca
      submission real). El único artefacto con sesiones testnet reales
      (`logs/mainnet_evidence.json`, `scripts/derive_mainnet_evidence.py`)
      tiene el schema VERIFICADO `{"sessions": [{"session_id",
      "net_pnl_usdt", "ended_at", "mode"}]}` — SIN campo `strategy`, por lo
      tanto SIN forma de bindearlo a un candidato/YAML minteado. El
      artefacto per-sesión que SÍ tiene identidad (`logs/sessions/
      <id>/snapshot.json`, campo `strategy`) existe, pero ninguna lógica de
      umbral/veredicto per-candidato está definida en código real para él —
      implementarla ahora sería inventar un contrato no verificado. Seam
      `GateContractNotDefined` fail-closed se mantiene; P1–P4 no dependen.

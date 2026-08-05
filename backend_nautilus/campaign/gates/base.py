"""Protocolo `Gate` + helpers de discovery/content-bind compartidos por todo
`campaign/gates/*` (design.md D-1/D-5; spec `campaign-gate-contract`).

Mirror deliberado del enfoque de
`backend_nautilus/live/robustness_gate.py::check_robustness_receipt` (glob
bajo `results_root` como pre-filtro barato, autoridad = match EXACTO de un
campo del artefacto -- nunca el nombre de directorio, content-bind sha256,
frescura fail-closed) -- NO se forkea un segundo mecanismo de discovery
(launch prompt, "REUSE this approach; do NOT fork a second discovery
mechanism"). La diferencia deliberada (design.md D-5): post-`MINTED` el bind
es contra `campaign_candidates.yaml_sha256` (el hash MINTEADO, provisto por
el caller vía `GateContext.minted_yaml_sha256`), no contra "el archivo YAML
actual en disco".

REGLA DE IMPORTS (design.md, tabla de capas): `contracts`, `machine`,
`backend_nautilus/live/robustness_gate.py` (stdlib-only),
`backend_nautilus/analysis/{wfo,scenarios}/contracts.py` -- NUNCA
`backend_nautilus/backtest/`, `indicators/`, `signals/`, `nautilus_trader`.
Los gates SOLO leen artefactos ya escritos por CLIs existentes -- ningun
modulo de este paquete spawnea un subprocess ni escribe un artefacto.

Este modulo no lee reloj ni fuente aleatoria: `GateContext.now_ms` (el
"ahora" del caller, en ms) es SIEMPRE provisto explicitamente -- ningun gate
llama `time.time()` para chequear frescura (spec `campaign-state-machine`
"No Clock, No Random Source", escaneo estructural `rglob` de
`test_campaign_states.py` que cubre TODO archivo bajo `campaign/`, incluido
este subpaquete).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.errors import ContentMismatchError


@dataclass(frozen=True)
class GateContext:
    """Insumo uniforme que todo `Gate.evaluate()` recibe (design.md D-5).

    `minted_yaml_sha256` es `None` para los gates PRE-`MINTED` (SMOKE) --
    el content-bind de la spec ("Content-Binding Via strategy_yaml_sha256")
    aplica SOLO a gates downstream de `MINTED`; un gate pre-`MINTED` que
    reciba `None` aca simplemente no ejecuta el chequeo (nada que bindear
    todavia). Un gate downstream de `MINTED` invocado con `minted_yaml_sha256
    is None` es un error de uso del caller (el driver, Fase 4) -- este
    modulo lo trata igual que cualquier hash ausente en el artefacto
    (`ContentMismatchError`), nunca lo asume "sin chequeo".

    `now_ms`/`produced_at_ms` son SIEMPRE el MISMO valor -- el momento en
    que el caller invoca `evaluate()` es tanto el "ahora" para chequeos de
    frescura como el `produced_at_ms` que se estampa en el `GateResult`
    resultante. Un unico timestamp, nunca dos relojes distintos dentro de
    la misma evaluacion."""

    campaign_id: str
    candidate_id: str
    strategy_name: str
    results_root: str
    now_ms: int
    minted_yaml_sha256: str | None = None


class Gate(Protocol):
    """Forma que debe cumplir todo gate de solo-lectura (design.md D-5).
    `gate_id` DEBE ser una clave declarada en `contracts.GATE_TARGETS` --
    `machine.apply_gate_result()` la usa para resolver el `to_state`."""

    gate_id: str

    def evaluate(self, ctx: GateContext) -> GateResult: ...


# ---------------------------------------------------------------------
# Discovery -- mirror de robustness_gate.py::check_robustness_receipt.
# ---------------------------------------------------------------------


def discover_candidate_dirs(results_root: str, glob_pattern: str) -> list[Path]:
    """Glob bajo `results_root` (pre-filtro barato, NUNCA la autoridad --
    el caller debe seguir verificando el campo de identidad del artefacto
    contra `strategy_name` exacto, mismo patron que
    `check_robustness_receipt`'s "authority = meta.strategy exact match,
    never the directory name"). Orden `sorted()` (mismo criterio que
    `robustness_gate.py`): mas nuevo NO esta garantizado ultimo por nombre
    de directorio solo -- los callers que necesiten "el mas fresco" deben
    comparar `generated_at`/`date_from`/`date_to` de cada candidato leido,
    nunca confiar en el orden del glob."""
    root = Path(results_root)
    if not root.is_dir():
        return []
    return sorted(root.glob(glob_pattern))


def read_json_artifact(path: Path) -> dict[str, Any] | None:
    """Lee + parsea un artefacto JSON, fail-closed: `None` si el archivo no
    existe, no es legible, no es JSON valido, o su raiz no es un objeto
    (mismo criterio que `robustness_gate.py::check_robustness_receipt` y
    `run_live_nautilus.py::_check_latency_receipt` -- "a well-formed but
    non-object top-level JSON... skip it exactly like malformed JSON").
    NUNCA levanta -- el caller decide si "artefacto ausente/corrupto" es
    `Verdict.ENGINE_ERROR` o una condicion mas dura (`ContentMismatchError`
    solo aplica al campo de hash, no a la lectura del artefacto en si)."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def sha256_file(path: Path) -> str | None:
    """sha256 hex del CONTENIDO del artefacto en disco -- este es el
    `GateResult.artifact_sha256` (evidencia de que bytes exactos leyo el
    gate), DISTINTO del content-bind contra `strategy_yaml_sha256` (que
    compara contra el hash del YAML MINTEADO, un campo DENTRO del
    artefacto -- ver `assert_content_bound`). `None` si el archivo no es
    legible (mismo fail-closed que `robustness_gate.py::_sha256_file`)."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


# ---------------------------------------------------------------------
# Content-bind -- spec "Content-Binding Via strategy_yaml_sha256".
# ---------------------------------------------------------------------


def assert_content_bound(
    *, artifact_path: str, stored_hash: object, expected_yaml_sha256: str | None
) -> None:
    """Content-bind uniforme (spec `campaign-gate-contract`,
    "Content-Binding Via strategy_yaml_sha256"): todo gate downstream de
    `MINTED` llama esto INCONDICIONALMENTE (Finding D, judgment day round de
    fix -- CRITICAL) ANTES de aceptar el veredicto de un artefacto -- nunca
    detras de un `if ctx.minted_yaml_sha256 is not None:` que salteaba el
    chequeo entero cuando el hash minteado no estaba disponible, dejando
    pasar como PASS un artefacto de CUALQUIER estrategia. `expected_
    yaml_sha256=None` (el caso documentado en `GateContext.minted_yaml_
    sha256`, "un gate downstream de MINTED invocado con None es un error de
    uso del caller") se trata exactamente igual que cualquier hash ausente
    en el artefacto: `stored_hash` real nunca es `None`, asi que la
    comparacion de abajo rehusa por mismatch de todas formas.

    - `stored_hash` ausente, `None`, tipo incorrecto, o string vacio ->
      `ContentMismatchError` (spec, escenario "Artifact with no embedded
      hash is refused, not assumed matching" -- NUNCA se asume que el
      artefacto pertenece al candidato actual solo porque el campo falta).
    - `stored_hash != expected_yaml_sha256` -> `ContentMismatchError` (spec,
      escenario "Mismatched hash refuses the artifact").
    - Matching exacto -> no-op (el caller procede a leer el veredicto).

    Este helper NUNCA calcula un hash nuevo -- reusa el MISMO campo/
    mecanismo que `scenarios.json`'s `meta.strategy_yaml_sha256` /
    `robustness_gate.py` ya usan (design.md D-5); nunca un esquema de
    hashing nuevo."""
    if not isinstance(stored_hash, str) or not stored_hash:
        raise ContentMismatchError(
            f"{artifact_path!r}: no trae strategy_yaml_sha256 en su envelope "
            f"-- rehusado (nunca se asume matching por ausencia del campo)"
        )
    if stored_hash != expected_yaml_sha256:
        raise ContentMismatchError(
            f"{artifact_path!r}: strategy_yaml_sha256={stored_hash!r} no "
            f"coincide con el hash minteado del candidato "
            f"({expected_yaml_sha256!r})"
        )


# ---------------------------------------------------------------------
# ENGINE_ERROR vs veredicto del candidato -- design.md D-5.
# ---------------------------------------------------------------------


def engine_error_result(
    *,
    gate_id: str,
    ctx: GateContext,
    artifact_path: str | None,
    artifact_sha256: str | None,
    reason: str,
) -> GateResult:
    """Construye un `GateResult` uniforme de `Verdict.ENGINE_ERROR` (design.md
    D-5, "artefacto ausente/corrupto o exit en {2 args, 5 abort} => ENGINE_
    ERROR"). `ENGINE_ERROR` es un VEREDICTO valido (spec "Every gate returns
    the same four-field-plus-verdict shape") -- nunca una excepcion. `details`
    guarda el motivo textual como evidencia de auditoria (nunca solo
    "crashed" sin contexto)."""
    return GateResult(
        gate_id=gate_id,
        campaign_id=ctx.campaign_id,
        candidate_id=ctx.candidate_id,
        verdict=Verdict.ENGINE_ERROR,
        artifact_path=artifact_path,
        artifact_sha256=artifact_sha256,
        details={"reason": reason},
        produced_at_ms=ctx.now_ms,
    )

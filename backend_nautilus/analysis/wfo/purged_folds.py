"""Generador puro de folds purge/embargo (rolling walk-forward).

Sin I/O, sin RNG, sin `datetime.now()`. Misma entrada -> misma salida,
siempre (byte-identica tras `dataclasses.asdict`). Ver design.md §3.
"""

from __future__ import annotations

from datetime import date, timedelta

from backend_nautilus.analysis.wfo.contracts import FoldSpec, WfoError


def _validate_fold_geometry(spec: FoldSpec) -> None:
    """Independent, post-construction purge/embargo invariant check.

    GROUP G (judgment-day round 3, dedup'd in the round-3 re-judge FIX 6):
    `generate_folds`'s loop used to ALSO run an inline "Guardrail #3" check
    that compared `is_to_purged + embargo_days` against `oos_from`, but both
    of those are derived from the SAME `fold_origin`/`is_days` base —
    algebraically that comparison reduces to `purge_days >= -1`, which is
    ALWAYS true given the `purge_days >= 0` guard already enforced earlier
    in this module. It was tautological/dead and gave false confidence
    against a future refactor that decouples `is_to`/`oos_from`'s
    derivation, so it was removed — this function is the sole guard now.

    This function is deliberately INDEPENDENT of that derivation: it only
    trusts the FINAL `FoldSpec` fields (`is_to`, `oos_from`, `embargo_days`
    — re-parsed from their emitted ISO strings), never the intermediate
    python variables used to build them. A hand-constructed FoldSpec with
    overlapping windows (unreachable via `generate_folds`'s own formula)
    still raises here — see test_wfo_folds.py's
    `test_validate_fold_geometry_catches_hand_constructed_overlap`.

    The geometric invariant itself (purge/embargo never overlaps IS/OOS
    when purge_days/embargo_days/is_days/oos_days are all validated at
    input) remains structurally guaranteed by `generate_folds`'s own
    formula — this is a defense-in-depth check on the emitted artifact,
    not a replacement for the input-validation guards above.
    """
    is_to = date.fromisoformat(spec.is_to)
    oos_from = date.fromisoformat(spec.oos_from)
    if not (is_to + timedelta(days=spec.embargo_days) < oos_from):
        raise WfoError(
            f"fold {spec.fold_id}: purge/embargo overlap (independent post-construction "
            f"check) — is_to={spec.is_to} + embargo_days={spec.embargo_days} not strictly "
            f"before oos_from={spec.oos_from}"
        )


def generate_folds(
    date_from: str,
    date_to: str,
    *,
    k_folds: int,
    is_days: int,
    oos_days: int,
    purge_days: int,
    embargo_days: int,
) -> list[FoldSpec]:
    """Genera `k_folds` folds rolling (anchored=False) con purge + embargo.

    Args:
        date_from: inicio de la ventana total, "YYYY-MM-DD" inclusive.
        date_to: fin de la ventana total, "YYYY-MM-DD" inclusive.
        k_folds: cantidad de folds a generar.
        is_days: dias de la ventana in-sample (antes del purge).
        oos_days: dias de la ventana out-of-sample; tambien el stride entre folds.
        purge_days: dias recortados del final de IS.
        embargo_days: dias de espacio muerto entre IS purgado y OOS.

    Returns:
        Lista de `FoldSpec`, 0-based, uno por fold.

    Raises:
        WfoError: si el purge/embargo invariant se viola en algun fold, o si
            la ventana total [date_from, date_to] no alcanza para `k_folds`.

    G4 (MEDIUM, judgment-day) — CAVEAT: `purge_days`/`embargo_days` son
    conteos de DIAS CALENDARIO, sin ningun vinculo con la duracion real de
    holding de los trades de la estrategia. Esta funcion es PURA geometria
    de fechas — no tiene (ni puede tener) acceso a `duration_seconds` de
    ningun trade real. Un trade que ABRE dentro de la ventana IS y CIERRA
    despues de terminado el embargo sigue "leakeando" informacion hacia OOS
    (su entrada fue influenciada por datos que tecnicamente son post-purge)
    salvo que el CALLER fije `embargo_days >= max holding esperado` de la
    estrategia bajo prueba. Aceptar `purge_days=0`/`embargo_days=0` es
    geometricamente VALIDO (no viola el invariante purge/embargo de fechas)
    pero NO es leak-proof a nivel de overlap de trades — esa garantia es
    responsabilidad del CALLER, no de esta funcion pura.
    """
    # Guardrail de fidelidad #0 (explicit raise, NUNCA bare assert): input
    # validation ANTES de cualquier aritmetica de fechas. El chequeo
    # geometrico de mas abajo (#3) NO detecta embargo_days negativo (se
    # cancela algebraicamente porque oos_from se construye con el mismo
    # embargo_days) ni purge_days >= is_days (ventana IS vacia/invertida).
    if k_folds < 1:
        raise WfoError(f"generate_folds: k_folds must be >= 1, got {k_folds}")
    if is_days < 1:
        raise WfoError(f"generate_folds: is_days must be >= 1, got {is_days}")
    if oos_days < 1:
        raise WfoError(f"generate_folds: oos_days must be >= 1, got {oos_days}")
    if purge_days < 0:
        raise WfoError(f"generate_folds: purge_days must be >= 0, got {purge_days}")
    if embargo_days < 0:
        raise WfoError(f"generate_folds: embargo_days must be >= 0, got {embargo_days}")
    if purge_days >= is_days:
        raise WfoError(
            f"generate_folds: purge_days ({purge_days}) must be < is_days "
            f"({is_days}) — purged IS window would be empty or inverted"
        )

    origin_from = date.fromisoformat(date_from)
    origin_to = date.fromisoformat(date_to)

    required_span = (k_folds - 1) * oos_days + is_days + embargo_days + oos_days
    last_day = origin_from + timedelta(days=required_span - 1)
    if last_day > origin_to:
        raise WfoError(
            f"generate_folds: date range too short for k_folds={k_folds} "
            f"(is_days={is_days}, oos_days={oos_days}, embargo_days={embargo_days}): "
            f"required last day {last_day.isoformat()} exceeds date_to={date_to} "
            f"by {(last_day - origin_to).days} day(s)"
        )

    folds: list[FoldSpec] = []
    for k in range(k_folds):
        fold_origin = origin_from + timedelta(days=oos_days * k)

        is_from = fold_origin
        is_to_raw = fold_origin + timedelta(days=is_days - 1)
        is_to_purged = is_to_raw - timedelta(days=purge_days)

        oos_from = fold_origin + timedelta(days=is_days + embargo_days)
        oos_to = oos_from + timedelta(days=oos_days - 1)

        # GROUP G (judgment-day round 3, dedup'd in the round-3 re-judge
        # FIX 6): the former inline "Guardrail #3" here was
        # tautological/dead — `is_to_purged`/`oos_from` are both derived
        # from the same `fold_origin`/`is_days` base, so the comparison
        # algebraically reduced to `purge_days >= -1`, always true given the
        # `purge_days >= 0` guard above. The real purge/embargo geometry
        # check runs post-construction, independently, on the emitted
        # `FoldSpec` — see `_validate_fold_geometry` below.
        gap_days = (oos_from - is_to_purged).days

        fold_spec = FoldSpec(
            fold_id=k,
            is_from=is_from.isoformat(),
            is_to=is_to_purged.isoformat(),
            oos_from=oos_from.isoformat(),
            oos_to=oos_to.isoformat(),
            purge_days=int(purge_days),
            embargo_days=int(embargo_days),
            gap_days=int(gap_days),
        )
        # GROUP G (judgment-day round 3): geometry is validated
        # post-construction by the INDEPENDENT `_validate_fold_geometry`
        # check, on the emitted FoldSpec itself (see its docstring).
        _validate_fold_geometry(fold_spec)
        folds.append(fold_spec)

    return folds

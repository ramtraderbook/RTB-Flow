"""Generador puro de folds purge/embargo (rolling walk-forward).

Sin I/O, sin RNG, sin `datetime.now()`. Misma entrada -> misma salida,
siempre (byte-identica tras `dataclasses.asdict`). Ver design.md §3.
"""

from __future__ import annotations

from datetime import date, timedelta

from backend_nautilus.analysis.wfo.contracts import FoldSpec, WfoError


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

        # Guardrail de fidelidad #3 (explicit raise, NUNCA bare assert): el
        # off-by-one purge/embargo es un statistical fidelity break — OOS no
        # puede "ver" IS a traves de indicadores de lookback-window.
        if not (is_to_purged + timedelta(days=embargo_days) < oos_from):
            raise WfoError(
                f"fold {k}: purge/embargo overlap — is_to_purged={is_to_purged.isoformat()} "
                f"+ embargo_days={embargo_days} not strictly before oos_from={oos_from.isoformat()}"
            )

        gap_days = (oos_from - is_to_purged).days

        folds.append(
            FoldSpec(
                fold_id=k,
                is_from=is_from.isoformat(),
                is_to=is_to_purged.isoformat(),
                oos_from=oos_from.isoformat(),
                oos_to=oos_to.isoformat(),
                purge_days=int(purge_days),
                embargo_days=int(embargo_days),
                gap_days=int(gap_days),
            )
        )

    return folds

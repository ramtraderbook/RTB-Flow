"""Funciones CORE compartidas entre los dos builders de cache Nautilus
(facade ``nautilus_cache.py::build_nautilus_cache`` y CLI
``scripts/build_cache_nautilus.py``).

Diseño (design D1): este modulo vive en el mismo paquete que ``cache.py`` y
debe permanecer SIEMPRE module-level y picklable-por-referencia, sin import
circular con ``scripts/``. La CLI distribuye chunks via
``multiprocessing.Pool`` con spawn en Windows, por lo que cualquier funcion
compartida invocada transitivamente desde un worker debe poder picklearse
correctamente. Los imports pesados (pandas, nautilus_trader, catalog_helpers)
se mantienen LAZY dentro de los cuerpos de funcion en otros modulos del
paquete — este modulo no los necesita en absoluto, ya que solo hace
aritmetica de fechas pura.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

_MS_PER_DAY = 86_400_000


def enumerate_days(date_from: str, date_to: str) -> list[tuple[str, int]]:
    """Enumera dias UTC inclusive entre ``date_from`` y ``date_to``.

    Byte-identico al comportamiento previo de ``scripts.build_cache_nautilus._parse_dates``
    y al helper inline ``_dates()`` de
    ``backend_nautilus.backtest.nautilus_cache.build_nautilus_cache``.

    Retorna una lista de tuplas ``(YYYY-MM-DD, epoch_ms)``.
    """
    dt = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    days: list[tuple[str, int]] = []
    while dt <= dt_end:
        days.append((dt.strftime("%Y-%m-%d"), int(dt.timestamp() * 1000)))
        dt += timedelta(days=1)
    return days


def chunk_with_warmup(
    days: list[tuple[str, int]],
    chunk_size: int,
    warmup: int,
    *,
    return_warmup_counts: bool = False,
) -> list[list[tuple[str, int]]] | tuple[list[list[tuple[str, int]]], list[int]]:
    """Divide ``days`` en chunks, inyectando un prefijo de warmup en cada
    chunk EXCEPTO el primero.

    Byte-identico al comportamiento previo de
    ``scripts.build_cache_nautilus._chunk_days`` y al loop inline de
    ``backend_nautilus.backtest.nautilus_cache.build_nautilus_cache``
    (lineas ~299-321 pre-refactor).

    El chunk 0 siempre debe arrancar "frio" — representa el borde inicial
    del rango pedido por el usuario, y un replay fresco de
    ``[date_from, date_to]`` nunca tiene warmup previo para su propio primer
    segmento. Inyectar warmup en el chunk 0 (como hacia la CLI antes del
    fix de fidelidad) pero no en el facade producia caches divergentes para
    el mismo rango — un bug de fidelidad de build, no cosmetico.

    Si ``chunk_size <= 0``, colapsa a un unico chunk con todos los dias
    (rama exclusiva de la CLI; el facade nunca invoca con ``chunk_days<=0``).

    Cuando ``return_warmup_counts`` es True, retorna ademas una lista
    paralela indicando cuantos dias LIDERES de cada chunk son warmup
    inyectado (no parte del rango pedido) — siempre 0 para el chunk 0,
    ``warmup`` para los chunks 1+. Los callers deben usar este conteo
    explicito en lugar de inferirlo de la longitud del chunk
    (``len(chunk) > warmup``), que clasifica mal dias reales pedidos como
    warmup cuando el propio slice de un chunk es mas largo que ``warmup``.
    """
    if chunk_size <= 0:
        chunks = [days]
        warmup_counts = [0]
        return (chunks, warmup_counts) if return_warmup_counts else chunks

    chunks: list[list[tuple[str, int]]] = []
    warmup_counts: list[int] = []
    for i in range(0, len(days), chunk_size):
        raw = days[i:i + chunk_size]
        if warmup > 0 and i > 0:
            warmup_start = raw[0][1] - warmup * _MS_PER_DAY
            warmup_days: list[tuple[str, int]] = []
            w_dt = datetime.fromtimestamp(warmup_start / 1000, tz=timezone.utc)
            for _ in range(warmup):
                warmup_days.append((w_dt.strftime("%Y-%m-%d"), int(w_dt.timestamp() * 1000)))
                w_dt += timedelta(days=1)
            chunks.append(warmup_days + raw)
            warmup_counts.append(warmup)
        else:
            chunks.append(raw)
            warmup_counts.append(0)

    return (chunks, warmup_counts) if return_warmup_counts else chunks


@dataclass
class ReplayDayOutcome:
    """Resultado de reproducir UN dia en el engine (design D6 — PR3 seam)."""

    ok: bool
    ticks: int
    error: Exception | None = None


def replay_one_day(
    *,
    engine: Any,
    snapper: Any,
    instrument: Any,
    df: Any,
    trade_ticks_from_df: Callable[[Any, Any], Any],
    bars_from_df: Callable[[Any, Any], Any],
) -> ReplayDayOutcome:
    """Reproduce UN dia en el engine ya construido (design D5/D6 — PR3 seam).

    Secuencia compartida entre el facade (``build_nautilus_cache``) y la CLI
    (``scripts/build_cache_nautilus.py::_build_chunk``):
    ``add_data -> sort_data -> snapper.clear -> run -> clear_data``.

    ``engine.clear_data()`` SIEMPRE corre (``finally``) — THE FIX (design D5):
    antes, la CLI llamaba ``clear_data()`` dentro del ``try``, por lo que una
    excepcion de ``engine.run()`` a mitad de chunk salteaba la limpieza y
    contaminaba el dia siguiente con datos del dia que fallo. El facade ya
    usaba ``finally`` correctamente; este seam estandariza ambos paths.

    ``engine``/``snapper`` son duck-typed (``BacktestEngine`` de Nautilus es
    inmutable/no monkeypatcheable) — los tests inyectan un motor FAKE para
    probar la contaminacion sin un replay real. ``trade_ticks_from_df`` y
    ``bars_from_df`` se pasan como parametros para preservar el seam de patch
    existente en ``catalog_helpers`` (el caller los resuelve en tiempo de
    llamada y los inyecta aca).

    Determinismo INVIOLABLE: el camino feliz (sin excepcion) no cambia de
    comportamiento — mismos valores cacheados bit-exact pre/post fix.
    """
    ticks_n = len(df)
    try:
        engine.add_data(trade_ticks_from_df(df, instrument), sort=False)
        engine.add_data(bars_from_df(df, instrument), sort=False)
        engine.sort_data()
        snapper.clear()
        engine.run(streaming=True)
        return ReplayDayOutcome(ok=True, ticks=ticks_n)
    except Exception as exc:
        return ReplayDayOutcome(ok=False, ticks=ticks_n, error=exc)
    finally:
        engine.clear_data()


def finalize_engine(engine: Any, *, on_error: Callable[[Exception], None] | None = None) -> None:
    """Apaga un BacktestEngine, enrutando fallos de ``engine.end()`` a ``on_error``.

    Seam de shutdown COMPARTIDO entre ambos builders de cache (facade + CLI),
    espejando el seam ``replay_one_day`` (design D5/D6 — F2). Los fallos de
    ``engine.end()`` NO se tragan silenciosamente: el sink ``on_error`` provisto
    por el caller los registra (p. ej. en ``report.errors``) para que
    ``is_complete`` refleje la salud del shutdown. Si no se pasa ``on_error``,
    la excepcion se propaga (fail-loud por defecto).

    Determinismo: el camino feliz no altera ningun valor cacheado — solo
    estandariza el apagado del engine entre los dos paths que antes divergian
    (el facade tragaba el error; la CLI nunca llamaba ``end()``).
    """
    try:
        engine.end()
    except Exception as exc:
        if on_error is not None:
            on_error(exc)
        else:
            raise

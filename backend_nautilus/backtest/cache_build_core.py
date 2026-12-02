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


# ---------------------------------------------------------------------------
# Guard de plan canonico (Finding A — A2)
# ---------------------------------------------------------------------------

class CacheBuildPlanError(RuntimeError):
    """Se lanza cuando un builder de cache recibe un plan de actores no-canonico.

    El cache de indicadores Nautilus es FULL-CANONICAL only (los 27 actores
    de FULL_ACTOR_ORDER, en ese orden). Conectar un plan reducido por
    dependencias requiere un code_hash bump deliberado + full rebuild.
    Este error expone esa wiring incorrecto antes de que se escriba o sirva
    cualquier cache viciado.
    """


def assert_full_canonical_plan(plan: Any) -> None:
    """Guard: los builders de cache DEBEN operar con el plan canonico completo.

    Se llama en ambos builders inmediatamente despues de ``plan = full_actor_plan()``
    y antes de ``build_raw_actors_and_strategy(...)``:
    - Facade: ``nautilus_cache.py`` (despues de linea 324).
    - CLI:    ``scripts/build_cache_nautilus.py::_build_chunk`` (despues de linea 211).

    El import de ``FULL_ACTOR_ORDER`` es DEFERRED (dentro del cuerpo) para no
    introducir imports pesados en el scope del modulo al momento de spawn de
    ``multiprocessing.Pool`` (mismo patron que ``replay_one_day`` y ``finalize_engine``).

    La comparacion es ORDER-SENSITIVE (lista, nunca set): un plan reordenado
    correctamente LEVANTA la excepcion — belt-and-suspenders intencional con
    ``_engine_order_hash``.
    """
    from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER  # noqa: PLC0415

    actors = list(getattr(plan, "actors", []))
    if actors != list(FULL_ACTOR_ORDER):
        raise CacheBuildPlanError(
            "Cache builder recibio un plan de actores no-canonico. El cache Nautilus "
            "es FULL-CANONICAL only. Conectar un plan reducido requiere agregar "
            "actor_planner.py al code_hash Y un full rebuild.\n"
            f"  expected actors = {list(FULL_ACTOR_ORDER)}\n"
            f"  received actors = {actors}"
        )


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
    warmup_before_first: int = 0,
) -> list[list[tuple[str, int]]] | tuple[list[list[tuple[str, int]]], list[int]]:
    """Divide ``days`` en chunks, inyectando un prefijo de warmup en cada
    chunk EXCEPTO el primero (salvo que ``warmup_before_first`` diga lo
    contrario — ver mas abajo).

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

    ``warmup_before_first`` (R1-001, range-driver continuation fix): cuando
    es > 0, el chunk 0 TAMBIEN recibe un prefijo de warmup de esa cantidad de
    dias (calculado IDENTICO a la rama ``i > 0``: ``raw[0][1] -
    warmup_before_first*_MS_PER_DAY``, iterando hacia adelante), y su entrada
    en ``warmup_counts`` pasa a ser ``warmup_before_first`` (no 0). Default 0
    preserva el comportamiento EXACTO de antes (chunk 0 siempre frio) — usado
    por el facade y por el primer sub-rango del range driver (el verdadero
    borde del rango total). El range driver lo usa para los sub-rangos de
    CONTINUACION: su "chunk 0" es en realidad un borde INTERIOR del rango
    total que un build CLI directo/contiguo alcanzaria CALIENTE (con el
    prefijo de warmup de 14 dias). Sin esto, cada sub-rango de continuacion
    congelaba en disco acumuladores sembrados en frio en cada borde mensual,
    estampados como si frio fuera correcto — un bug de fidelidad indetectable
    por el gate de verificacion (que replaya la misma ventana fria desde los
    metadatos). Los chunks i>=1 quedan SIN CAMBIOS.
    """
    if chunk_size <= 0:
        chunks = [days]
        warmup_counts = [0]
        if warmup_before_first > 0 and days:
            warmup_start = days[0][1] - warmup_before_first * _MS_PER_DAY
            prefix_days: list[tuple[str, int]] = []
            w_dt = datetime.fromtimestamp(warmup_start / 1000, tz=timezone.utc)
            for _ in range(warmup_before_first):
                prefix_days.append((w_dt.strftime("%Y-%m-%d"), int(w_dt.timestamp() * 1000)))
                w_dt += timedelta(days=1)
            chunks = [prefix_days + days]
            warmup_counts = [warmup_before_first]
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
        elif warmup_before_first > 0 and i == 0 and raw:
            # R1-001: inject a warmup_before_first-day prefix into chunk 0
            # too, identical to the i>0 branch above but keyed off
            # warmup_before_first instead of warmup.
            warmup_start = raw[0][1] - warmup_before_first * _MS_PER_DAY
            warmup_days = []
            w_dt = datetime.fromtimestamp(warmup_start / 1000, tz=timezone.utc)
            for _ in range(warmup_before_first):
                warmup_days.append((w_dt.strftime("%Y-%m-%d"), int(w_dt.timestamp() * 1000)))
                w_dt += timedelta(days=1)
            chunks.append(warmup_days + raw)
            warmup_counts.append(warmup_before_first)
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
    bar_carry: Any = None,
    window_end_ms: int | None = None,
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
        ticks = trade_ticks_from_df(df, instrument)
        if ticks:
            engine.add_data(ticks, sort=False)
        bars = (bars_from_df(df, instrument, carry=bar_carry, window_end_ms=window_end_ms)
                if window_end_ms is not None else bars_from_df(df, instrument))
        if bars:
            engine.add_data(bars, sort=False)
        snapper.clear()
        if ticks or bars:
            engine.sort_data()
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

"""IndicatorStreamCache — capa de cacheo del stream completo de indicadores.

Idea central
============

El backtest re-computa el mismo stream de indicadores para cada strategy
evaluada. Eso es desperdicio masivo cuando se prueban miles de strategies
en el mismo rango de fechas. Este módulo separa los dos costos:

  1. Compute de indicadores (caro, determinístico): ocurre UNA SOLA VEZ por
     rango de fechas. Se serializa a disco como cache.
  2. Evaluación de strategy (barato, único por strategy): consume el cache,
     corre signal_engine + simulator. Skip total de process_trade_sync.

Fidelity garantizada porque:
- Los valores en cache son IDÉNTICOS a los que vendrían del replay full
  (mismo código, misma data → mismo output, ver test_backtest_determinism).
- El signal_engine y simulator corren con la misma lógica en ambos casos.
- La única diferencia es de dónde vienen los indicadores: de process_trade_sync
  (live/replay) vs de un dict precomputado (cache).

Speedup esperado: ~50-100x para iteración de strategies sobre rango cacheado.

Arquitectura
============

CacheBuilder (escritura)
------------------------
Wrapper sobre BacktestReplay que captura snapshots del registry en cada
evaluate boundary. Snapshot = {module: {indicator: value}} via
registry.get_snapshot(). También captura segment metadata (OHLC, ts) para
permitir exit-checks correctos en cache mode.

CacheReader (lectura)
---------------------
Carga el pickle, expone iterador de eventos cronológicos:
  - Eventos tipo "segment": tiene OHLC del segmento → simulator.on_price_update
    + check de exits si hay posición
  - Eventos tipo "evaluate": tiene snapshot del registry → restore en registry
    + signal_engine.evaluate(ts)

replay_strategy_from_cache (entrypoint)
---------------------------------------
Función de alto nivel: dado cache_path + strategy_yaml + config, monta
signal_engine + simulator, itera eventos, retorna metrics igual que
BacktestReplay.run.

Formato del cache
=================
Pickle gzip por simplicidad MVP. Switch a parquet/feather si tamaño/perf
lo justifican. Schema:

  {
    "metadata": {
        "version": 1,
        "code_hash": str,         # git short SHA
        "date_from": str,         # ISO date
        "date_to": str,
        "symbol": str,
        "indicator_update_interval": int,
        "built_at": float,        # epoch wall (solo info)
    },
    "events": [
        # Tipo segment
        {"type": "seg", "ts_first": int, "ts_last": int,
         "seg_high": float, "seg_low": float, "seg_close": float},
        # Tipo evaluate (siempre va DESPUÉS de seg cuando aplica)
        {"type": "eval", "ts": int, "snapshot": dict[str, dict[str, Any]]},
        # Tipo daily_reset (boundary)
        {"type": "daily_reset"},
        ...
    ],
  }
"""

from __future__ import annotations

import gzip
import logging
import pickle
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger(__name__)

CACHE_FORMAT_VERSION = 1


def _day_key_from_ts_ms(ts_ms: int) -> str:
    """Devuelve YYYY-MM-DD UTC del timestamp (formato día canónico)."""
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def _git_short_sha() -> str:
    """Best-effort git short SHA para versionar caches."""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        return out.decode().strip()
    except Exception:
        return "unknown"


class CacheBuilder:
    """Acumula eventos del replay para serializar como indicator stream cache.

    Uso típico desde BacktestReplay (con `capture_to=path`):
      builder = CacheBuilder(path, metadata={...})
      builder.record_segment(ts_first, ts_last, seg_high, seg_low, seg_close)
      builder.record_evaluate(ts, registry.get_snapshot())
      builder.record_daily_reset()
      builder.finalize()  # escribe a disco

    Eventos en orden cronológico — el reader los reproduce uno por uno.
    """

    def __init__(self, output_path: str | Path, metadata: dict) -> None:
        self.output_path = Path(output_path)
        self.metadata = {
            "version": CACHE_FORMAT_VERSION,
            "code_hash": _git_short_sha(),
            **metadata,
        }
        self._events: list[dict] = []

    def record_segment(
        self,
        ts_first: int,
        ts_last: int,
        seg_high: float,
        seg_low: float,
        seg_close: float,
    ) -> None:
        """Registra los OHLC de un segmento para que el cache replay pueda
        replicar las MAE/MFE checks y exit triggers."""
        self._events.append({
            "type": "seg",
            "ts_first": ts_first,
            "ts_last": ts_last,
            "seg_high": seg_high,
            "seg_low": seg_low,
            "seg_close": seg_close,
        })

    def record_evaluate(self, ts: int, snapshot: dict[str, dict[str, Any]]) -> None:
        """Registra un evaluate boundary con snapshot completo del registry.

        snapshot = {module_name: {indicator_name: value}} — se obtiene via
        registry.get_snapshot() en el replay original.
        """
        self._events.append({
            "type": "eval",
            "ts": ts,
            "snapshot": snapshot,
        })

    def record_daily_reset(self) -> None:
        """Marca un cruce de día (reset_daily se debe llamar en replay)."""
        self._events.append({"type": "daily_reset"})

    def finalize(self) -> dict:
        """Escribe el cache a disco. Retorna stats."""
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "metadata": self.metadata,
            "events": self._events,
        }
        with gzip.open(self.output_path, "wb", compresslevel=4) as fh:
            pickle.dump(payload, fh, protocol=pickle.HIGHEST_PROTOCOL)

        n_segs = sum(1 for e in self._events if e["type"] == "seg")
        n_evals = sum(1 for e in self._events if e["type"] == "eval")
        size_mb = self.output_path.stat().st_size / (1024 * 1024)
        stats = {
            "events_total": len(self._events),
            "segments": n_segs,
            "evaluates": n_evals,
            "file_size_mb": round(size_mb, 2),
            "path": str(self.output_path),
        }
        logger.info(
            "IndicatorCache built: %s — %d events (%d segs, %d evals), %.2f MB",
            self.output_path.name, len(self._events), n_segs, n_evals, size_mb,
        )
        return stats


class DailyCacheBuilder:
    """Versión multi-día del CacheBuilder.

    Escribe un archivo por día UTC en cache_dir/YYYY-MM-DD.pkl.gz.
    Auto-flush al detectar cambio de día (basado en ts_first del segmento).

    Permite construir cache incrementalmente:
      - Hoy buildeás 2026-01-01 a 2026-03-31 → 90 archivos
      - Mañana extendés a 2026-06-30 → solo build 91 días nuevos
      - Cualquier strategy puede evaluar sobre cualquier subset de días
        sin re-buildear nada.
    """

    def __init__(
        self,
        cache_dir: str | Path,
        metadata_base: dict,
        min_save_day: str | None = None,
    ) -> None:
        """Construye un cache multi-día con un archivo por día UTC.

        Args:
            cache_dir: directorio destino.
            metadata_base: metadata embebida en cada archivo.
            min_save_day: si está seteado (YYYY-MM-DD), los días anteriores se
                computan pero NO se escriben — modo warmup. Permite que un
                chunk del cache build calienta indicators cross-day sin
                contaminar el output. Default: None = escribe todos los días.
        """
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.metadata_base = {
            "version": CACHE_FORMAT_VERSION,
            "code_hash": _git_short_sha(),
            **metadata_base,
        }
        self.min_save_day = min_save_day
        self._current_day: str | None = None
        self._events: list[dict] = []
        self._days_written: list[str] = []
        self._days_skipped_warmup: list[str] = []

    def _maybe_rollover(self, ts_ms: int) -> None:
        """Detecta cambio de día y flushea el buffer actual."""
        day = _day_key_from_ts_ms(ts_ms)
        if day != self._current_day:
            self._flush_current_day()
            self._current_day = day

    def _flush_current_day(self) -> None:
        if not self._events or self._current_day is None:
            return
        # Warmup skip: si min_save_day está seteado y el día actual es anterior,
        # descartamos los events sin escribir. Indicators YA acumularon state
        # cross-day en el registry — eso es lo único que importa.
        if self.min_save_day is not None and self._current_day < self.min_save_day:
            logger.info(
                "  cache day %s: warmup (%d events descartados, no se escribe)",
                self._current_day, len(self._events),
            )
            self._days_skipped_warmup.append(self._current_day)
            self._events = []
            return
        path = self.cache_dir / f"{self._current_day}.pkl.gz"
        metadata = {**self.metadata_base, "day": self._current_day}
        payload = {"metadata": metadata, "events": self._events}
        with gzip.open(path, "wb", compresslevel=4) as fh:
            pickle.dump(payload, fh, protocol=pickle.HIGHEST_PROTOCOL)
        size_mb = path.stat().st_size / (1024 * 1024)
        logger.info(
            "  cache day %s: %d events (%.2f MB)",
            self._current_day, len(self._events), size_mb,
        )
        self._days_written.append(self._current_day)
        self._events = []

    def record_segment(
        self,
        ts_first: int,
        ts_last: int,
        seg_high: float,
        seg_low: float,
        seg_close: float,
    ) -> None:
        self._maybe_rollover(ts_first)
        self._events.append({
            "type": "seg",
            "ts_first": ts_first,
            "ts_last": ts_last,
            "seg_high": seg_high,
            "seg_low": seg_low,
            "seg_close": seg_close,
        })

    def record_evaluate(self, ts: int, snapshot: dict[str, dict[str, Any]]) -> None:
        self._maybe_rollover(ts)
        self._events.append({"type": "eval", "ts": ts, "snapshot": snapshot})

    def record_daily_reset(self) -> None:
        # NOTA: daily_reset se dispara DESPUÉS del cruce de día. Para que el
        # reset quede en el día NUEVO (no en el anterior), no hacemos
        # rollover acá — el próximo record_segment con el nuevo ts ya
        # rollover'á y este reset terminará en el archivo correcto si lo
        # consumimos primero. Pero como queremos que el reset_daily se
        # ejecute al INICIO del día nuevo, lo metemos al buffer corriente
        # y dejamos que se flushee con el día actual o el nuevo segun
        # cuando aparezca. En la práctica, daily_reset llega DESPUÉS de un
        # segmento del nuevo día (ese segmento ya rollover'ó), así que el
        # reset cae en el día nuevo. ✓
        self._events.append({"type": "daily_reset"})

    def finalize(self) -> dict:
        """Flushea el último día y retorna stats."""
        self._flush_current_day()
        total_size_mb = sum(
            (self.cache_dir / f"{d}.pkl.gz").stat().st_size
            for d in self._days_written
        ) / (1024 * 1024)
        stats = {
            "days_written": len(self._days_written),
            "days_skipped_warmup": len(self._days_skipped_warmup),
            "first_day": self._days_written[0] if self._days_written else None,
            "last_day": self._days_written[-1] if self._days_written else None,
            "total_size_mb": round(total_size_mb, 2),
            "dir": str(self.cache_dir),
        }
        logger.info(
            "DailyCache built: %s — %d days written (%d warmup skipped), %.2f MB total",
            self.cache_dir, len(self._days_written),
            len(self._days_skipped_warmup), total_size_mb,
        )
        return stats


class CacheReader:
    """Lee uno o más caches y expone iterador cronológico de eventos.

    Acepta:
    - Path a un archivo .pkl.gz único (cache de un build full-range)
    - Path a un directorio con archivos YYYY-MM-DD.pkl.gz (cache multi-día)

    En modo directorio, opcionalmente filtra por date_from/date_to inclusivo
    (ambos en formato YYYY-MM-DD). Los días se cargan en orden cronológico.
    """

    def __init__(
        self,
        cache_path: str | Path,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> None:
        self.cache_path = Path(cache_path)
        self._files: list[Path] = []

        if self.cache_path.is_dir():
            day_files = sorted(self.cache_path.glob("*.pkl.gz"))
            for f in day_files:
                day = f.name.replace(".pkl.gz", "")
                if date_from is not None and day < date_from:
                    continue
                if date_to is not None and day > date_to:
                    continue
                self._files.append(f)
            if not self._files:
                raise FileNotFoundError(
                    f"No cache files in {self.cache_path} matching "
                    f"date_from={date_from} date_to={date_to}"
                )
        else:
            self._files.append(self.cache_path)

        # Lazy: NO cargar pickles en el constructor. Solo escaneamos nombres.
        # La metadata del primer archivo se lee on-demand al primer acceso.
        # Antes el constructor abría los 192 archivos solo para leer metadata
        # (deserializando 1.5GB de events que después descartaba) → ~143s
        # cold de puro waste.
        self._metadata_first: dict | None = None
        self._metadata_first_loaded: bool = False
        self._code_hash_mismatches: list[tuple[str, str]] | None = None

    def _load_first_metadata(self) -> dict:
        """Lee metadata solo del primer archivo. O(1) en cantidad de archivos."""
        if not self._metadata_first_loaded:
            if self._files:
                with gzip.open(self._files[0], "rb") as fh:
                    payload = pickle.load(fh)
                meta = payload["metadata"]
                if meta.get("version") != CACHE_FORMAT_VERSION:
                    raise ValueError(
                        f"Cache version mismatch: file={self._files[0].name} "
                        f"v={meta.get('version')} expected={CACHE_FORMAT_VERSION}. Rebuild."
                    )
                self._metadata_first = meta
            self._metadata_first_loaded = True
        return self._metadata_first or {}

    @property
    def metadata(self) -> dict:
        """Lazy: lee metadata del primer archivo en el primer acceso."""
        return self._load_first_metadata()

    def iter_events(self) -> Iterator[dict]:
        """Streaming reader: yields events archivo-por-archivo.

        Memoria constante (~10 MB por archivo) en lugar de cargar 1.5GB
        upfront. Cada archivo se cierra antes de abrir el siguiente — el
        GC libera la memoria entre iteraciones.

        ── Daily reset entre archivos ──────────────────────────────────────
        El cache build genera un archivo por DÍA UTC procesando cada día
        independientemente (hoy: `run_backtest.py --build-cache-dir`; antes
        también el retirado `build_cache_incremental.py`). Como _replay_precise
        arranca con prev_day=-1 fresh por cada build, el cruce de día nunca
        ocurre dentro de UN solo build → no se registra daily_reset.

        Al leer múltiples días seguidos, necesitamos inyectar daily_reset
        entre archivos para que el signal_engine resetee correctamente
        max_daily_trades, cooldowns, etc. Sin esto, los counters se acumulan
        de forma incorrecta a lo largo de meses (bug observado: strategies
        permisivas que daban solo 10 trades en 6 meses).
        """
        prev_day: str | None = None
        for f in self._files:
            with gzip.open(f, "rb") as fh:
                payload = pickle.load(fh)
            day_key = f.name.replace(".pkl.gz", "")
            # Inyectar daily_reset al cruzar de archivo (= cruzar de día UTC).
            # Necesario para que signal_engine resetee max_daily_trades cuando
            # el cache es multi-día y cada archivo fue construido independiente.
            if prev_day is not None and day_key != prev_day:
                yield {"type": "daily_reset"}
            prev_day = day_key
            yield from payload["events"]
            # payload sale de scope al next iter → GC libera memoria

    def __len__(self) -> int:
        """Cantidad de ARCHIVOS (no events). Evita materializar todo.

        Para conteo exacto de events, usar count_events() (también
        materializa pero al menos es explícito en la intención).
        """
        return len(self._files)

    def count_events(self) -> int:
        """Cuenta exacta de events streaming (NO carga todo a memoria a la vez)."""
        return sum(1 for _ in self.iter_events())

    @property
    def code_hash(self) -> str:
        return self.metadata.get("code_hash", "unknown")

    @property
    def n_days(self) -> int:
        """Número de archivos de día cargados (1 si es single-file)."""
        return len(self._files)

    def assert_compatible_code(self) -> None:
        """Warning si el primer cache fue construido con otro commit.

        Solo chequea el primer archivo (lazy) para no pagar el costo de
        deserializar 192 archivos solo por code_hash. Si el primer archivo
        es de otro commit, asumimos que la mayoría también lo serán.
        """
        current = _git_short_sha()
        first = self._load_first_metadata()
        cached = first.get("code_hash", "unknown")
        if current != cached and cached != "unknown":
            logger.warning(
                "Cache primer archivo construido con code_hash=%s, current=%s. "
                "Pipeline puede haber cambiado — considerar rebuild si tocaste "
                "backend/indicators/*.",
                cached, current,
            )


# ─── Cache replay entrypoint ───────────────────────────────────────────────

def _restore_registry_state(registry, snapshot: dict[str, dict[str, Any]], ts_ms: int) -> None:
    """Inyecta el snapshot cacheado en el registry.

    Mutates IndicatorValue wrappers IN-PLACE when ya existen, evitando
    la alocación de ~41M dataclass instances en 6 meses (cProfile mostró
    esta función como 48% del wall time del replay).
    """
    from backend.indicators.base import IndicatorValue
    ts_f = float(ts_ms)
    for module_name, values in snapshot.items():
        module = registry.get_module(module_name)
        if module is None:
            continue
        existing_map = module._indicators
        for ind_name, value in values.items():
            iv = existing_map.get(ind_name)
            if iv is None:
                existing_map[ind_name] = IndicatorValue(
                    name=ind_name, value=value, module=module_name,
                    timestamp=ts_f, timeframe=None, metadata={},
                )
            else:
                iv.value = value
                iv.timestamp = ts_f


async def replay_strategy_from_cache(
    cache_path: str | Path,
    strategy_yaml_path: str | Path,
    config,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict:
    """Evalúa una strategy contra un indicator stream cache pre-construido.

    Equivalente a BacktestReplay.run() pero skip TOTAL de process_trade_sync.
    Speedup esperado: 50-100x vs full replay para iteración de strategies.

    Args:
        cache_path: ruta a .pkl.gz único O a un directorio con días
            YYYY-MM-DD.pkl.gz (multi-day cache).
        strategy_yaml_path: ruta a un YAML de strategy (o directorio).
        config: BacktestConfig (initial_capital, leverage, etc.).
        date_from: filtra días desde (formato YYYY-MM-DD, solo si cache_path
            es un directorio).
        date_to: filtra días hasta (formato YYYY-MM-DD, solo si cache_path
            es un directorio).

    Returns:
        Dict con metrics, trades, equity_curve — mismo shape que
        BacktestReplay.run().
    """
    import os
    from backend.backtest.replay import BacktestReplay
    from backend.backtest.simulator import TradeSimulator
    from backend.backtest.metrics import BacktestMetrics
    from backend.signals.engine import SignalEngine

    reader = CacheReader(cache_path, date_from=date_from, date_to=date_to)
    reader.assert_compatible_code()

    # Setup minimal: registry vacío (los modules SOLO van a recibir snapshots).
    # Reusamos _setup_modules de BacktestReplay para tener los mismos modules
    # registrados que el replay full.
    replay = BacktestReplay()
    if config.mode == "full":
        # full mode no soportado en cache MVP (depth dinámico, requiere mas trabajo)
        raise NotImplementedError("Cache replay aún no soporta modo full")
    registry, _, _ = replay._setup_modules()

    # SignalEngine + estrategia
    signal_engine = SignalEngine(registry)
    signal_engine.set_backtest_mode(True, mode_str=config.mode)
    signal_engine.trigger_evaluator._freshness_tracker = None
    signal_engine.exit_manager._freshness_tracker = None

    # Cargar strategy: si es directorio usar load_strategies_from_dir, si es
    # un archivo individual cargarlo
    strategy_path = Path(strategy_yaml_path)
    if strategy_path.is_dir():
        signal_engine.load_strategies_from_dir(str(strategy_path))
    else:
        # Wrapper: cargar el directorio padre y filtrar por nombre
        signal_engine.load_strategies_from_dir(str(strategy_path.parent))
        target_name = strategy_path.stem
        signal_engine.strategies = {
            k: v for k, v in signal_engine.strategies.items()
            if k == target_name
        }
    if config.force_enabled:
        for s in signal_engine.strategies.values():
            s.enabled = True

    # Inicializar modules en backtest mode (necesario para flags internos)
    general_mod = registry.get_module("general")
    orderflow_mod = registry.get_module("orderflow")
    if general_mod is not None:
        await general_mod.initialize_for_backtest()
    if orderflow_mod is not None:
        await orderflow_mod.initialize_for_backtest(has_liquidation_data=False)

    sim = TradeSimulator(config)

    # Callback signals→sim (mismo patrón que BacktestReplay)
    _exit_guard = {"on": False}
    async def _on_signal(signal) -> None:
        if _exit_guard["on"]:
            return
        signal_type = signal.type.value if hasattr(signal.type, "value") else str(signal.type)
        if signal_type in ("LONG", "SHORT", "CLOSE_LONG", "CLOSE_SHORT"):
            price = signal.price or sim.current_price
            if price and price > 0:
                sim.on_signal(signal, price, signal.timestamp)

    signal_engine.register_signal_callback(_on_signal)

    last_price = 0.0
    last_ts = 0

    logger.info(
        "Replaying strategy %s desde cache (%d archivos, streaming)",
        list(signal_engine.strategies.keys()),
        len(reader),
    )

    for event in reader.iter_events():
        etype = event["type"]

        if etype == "seg":
            ts_first = event["ts_first"]
            ts_last = event["ts_last"]
            seg_high = event["seg_high"]
            seg_low = event["seg_low"]
            seg_close = event["seg_close"]

            # MAE/MFE + Exit check (mismo patrón que _replay_precise:838-849)
            if sim.position_open:
                for check_price, check_ts in [
                    (seg_low, ts_first),
                    (seg_high, ts_last),
                    (seg_close, ts_last),
                ]:
                    sim.on_price_update(check_price, check_ts)
                    if signal_engine._current_position is not None:
                        fully_closed = await replay._check_exit_at_price(
                            signal_engine, sim, check_price, check_ts,
                        )
                        if fully_closed:
                            break

            sim.on_price_update(seg_close, ts_last)
            last_price = seg_close
            last_ts = ts_last

        elif etype == "daily_reset":
            # NOTA: solo reset signal_engine (daily_trade_count + daily_pnl).
            # NO llamamos registry.reset_daily() porque en cache replay los
            # IndicatorValue.value se restauran desde el snapshot en cada eval
            # event — el state interno de los sub-calculadores (delta._session_delta
            # etc.) es irrelevante porque nadie lo lee (process_trade_sync
            # nunca se llama). Llamarlo introducia inconsistencia entre el
            # state interno reseteado y los valores cacheados.
            signal_engine.reset_daily()

        elif etype == "eval":
            ts = event["ts"]
            snapshot = event["snapshot"]
            # Inyectar el snapshot del registry y evaluar
            _restore_registry_state(registry, snapshot, ts)
            await signal_engine.evaluate(float(ts))

    # Cerrar posición final si quedó abierta
    if sim.position_open and last_price > 0:
        sim.force_close_all(last_price, last_ts)

    # Métricas
    metrics = BacktestMetrics.calculate(
        sim.trade_history, config.initial_capital, sim.equity_curve
    )

    return {
        "metrics": metrics,
        "trades": sim.trade_history,
        "equity_curve": sim.equity_curve,
    }


# ─── Capa 2 — Multi-strategy parallel evaluation ───────────────────────────

async def evaluate_strategies_from_cache(
    cache_path: str | Path,
    strategy_yaml_paths: list[str | Path],
    config,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, dict]:
    """Evalúa MUCHAS strategies contra el mismo cache en una sola pasada.

    Optimización vs llamar replay_strategy_from_cache N veces:
    - 1 sola iteración del cache (no N)
    - 1 sola restauración del registry por evento (no N)
    - Cada strategy tiene su propio (SignalEngine, TradeSimulator) → posiciones
      independientes, sin competencia por el slot único de signal_engine.

    Para 1000 strategies × 1 día: Capa 1 sola = ~33 min (1000 × 2s); Capa 2 =
    ~3-5 min (1 cache pass + 288k evaluaciones livianas).

    Args:
        cache_path: ruta al cache (.pkl.gz)
        strategy_yaml_paths: lista de paths a YAMLs de strategy
        config: BacktestConfig base. Cada strategy obtiene una copia con
                strategy_name actualizado.

    Returns:
        Dict {strategy_name: {metrics, trades, equity_curve}} — uno por strategy.
        Si una strategy falla a cargar/inicializar, su entrada tendrá
        {"error": str} en lugar de metrics.

    Fidelity: cada strategy aislada da resultados IDÉNTICOS bit-exact a
    correr replay_strategy_from_cache solo para ella. Validado por
    test_indicator_cache_fidelity (Capa 1) + test_indicator_cache_multi
    (Capa 2).
    """
    import dataclasses as _dc
    from pathlib import Path as _P
    from backend.backtest.replay import BacktestReplay
    from backend.backtest.simulator import TradeSimulator
    from backend.backtest.metrics import BacktestMetrics
    from backend.signals.engine import SignalEngine

    reader = CacheReader(cache_path, date_from=date_from, date_to=date_to)
    reader.assert_compatible_code()

    if config.mode == "full":
        raise NotImplementedError("Cache replay aún no soporta modo full")

    # Setup compartido: una sola instancia de registry (el snapshot se inyecta
    # ahí y todas las strategies leen del mismo objeto).
    replay = BacktestReplay()
    registry, general_mod, orderflow_mod = replay._setup_modules()
    await general_mod.initialize_for_backtest()
    await orderflow_mod.initialize_for_backtest(has_liquidation_data=False)

    # ── Setup por strategy: cada una con su propio engine + sim ───────────
    # Cada engine tiene su _current_position propia. Comparten el registry
    # (read-only desde la perspectiva del signal_engine en backtest).
    @_dc.dataclass
    class _StrategyContext:
        name: str
        engine: SignalEngine
        sim: TradeSimulator
        exit_guard: dict  # mutable dict {"on": bool} para closure

    contexts: list[_StrategyContext] = []
    errors: dict[str, dict] = {}

    for yaml_path in strategy_yaml_paths:
        yp = _P(yaml_path)
        if not yp.exists():
            errors[yp.stem] = {"error": f"YAML not found: {yp}"}
            continue
        try:
            # Per-strategy config (con name único)
            per_cfg = _dc.replace(config, strategy_name=yp.stem)

            engine = SignalEngine(registry)
            engine.set_backtest_mode(True, mode_str=config.mode)
            engine.trigger_evaluator._freshness_tracker = None
            engine.exit_manager._freshness_tracker = None

            # Cargar solo este YAML aislado (el dir padre puede tener otros)
            engine.load_strategies_from_dir(str(yp.parent))
            engine.strategies = {k: v for k, v in engine.strategies.items() if k == yp.stem}
            if not engine.strategies:
                errors[yp.stem] = {"error": "Strategy no se cargó (nombre no encontrado tras filtro)"}
                continue
            if per_cfg.force_enabled:
                for s in engine.strategies.values():
                    s.enabled = True

            sim = TradeSimulator(per_cfg)
            exit_guard = {"on": False}

            # Capturar por nombre — closures sobre engine/sim/exit_guard
            def _make_callback(_sim, _guard):
                async def _on_signal(signal):
                    if _guard["on"]:
                        return
                    signal_type = signal.type.value if hasattr(signal.type, "value") else str(signal.type)
                    if signal_type in ("LONG", "SHORT", "CLOSE_LONG", "CLOSE_SHORT"):
                        price = signal.price or _sim.current_price
                        if price and price > 0:
                            _sim.on_signal(signal, price, signal.timestamp)
                return _on_signal

            engine.register_signal_callback(_make_callback(sim, exit_guard))
            contexts.append(_StrategyContext(
                name=yp.stem, engine=engine, sim=sim, exit_guard=exit_guard,
            ))
        except Exception as exc:
            errors[yp.stem] = {"error": f"Setup failed: {exc}"}

    logger.info(
        "Evaluando %d strategies desde cache (%d archivos, streaming)",
        len(contexts), len(reader),
    )

    # ── Iteración única del cache ─────────────────────────────────────────
    last_price = 0.0
    last_ts = 0

    for event in reader.iter_events():
        etype = event["type"]

        if etype == "seg":
            ts_first = event["ts_first"]
            ts_last = event["ts_last"]
            seg_high = event["seg_high"]
            seg_low = event["seg_low"]
            seg_close = event["seg_close"]

            # Cada strategy hace MAE/MFE + exit check independiente
            for ctx in contexts:
                if ctx.sim.position_open:
                    for check_price, check_ts in [
                        (seg_low, ts_first),
                        (seg_high, ts_last),
                        (seg_close, ts_last),
                    ]:
                        ctx.sim.on_price_update(check_price, check_ts)
                        if ctx.engine._current_position is not None:
                            fully_closed = await replay._check_exit_at_price(
                                ctx.engine, ctx.sim, check_price, check_ts,
                            )
                            if fully_closed:
                                break
                ctx.sim.on_price_update(seg_close, ts_last)

            last_price = seg_close
            last_ts = ts_last

        elif etype == "daily_reset":
            # Solo reset cada engine (daily_trade_count + daily_pnl).
            # NO llamamos registry.reset_daily() — ver nota en
            # replay_strategy_from_cache.
            for ctx in contexts:
                ctx.engine.reset_daily()

        elif etype == "eval":
            ts = event["ts"]
            snapshot = event["snapshot"]
            # UNA sola restauración del registry — todas las strategies leen
            # del mismo objeto.
            _restore_registry_state(registry, snapshot, ts)
            for ctx in contexts:
                await ctx.engine.evaluate(float(ts))

    # ── Cerrar posiciones abiertas + métricas ────────────────────────────
    results: dict[str, dict] = dict(errors)
    for ctx in contexts:
        if ctx.sim.position_open and last_price > 0:
            ctx.sim.force_close_all(last_price, last_ts)
        metrics = BacktestMetrics.calculate(
            ctx.sim.trade_history, config.initial_capital, ctx.sim.equity_curve
        )
        results[ctx.name] = {
            "metrics": metrics,
            "trades": ctx.sim.trade_history,
            "equity_curve": ctx.sim.equity_curve,
        }

    return results


# ─── Capa 3 — Process pool parallelism ─────────────────────────────────────

def _worker_eval_chunk(
    cache_path_str: str,
    strategy_paths_chunk: list[str],
    config_dict: dict,
    date_from: str | None,
    date_to: str | None,
) -> dict[str, dict]:
    """Worker function para multiprocessing.Pool. Top-level por requirement
    de pickling en Windows (spawn).

    Reconstruye un BacktestConfig desde el dict serializado, llama a
    evaluate_strategies_from_cache para su chunk de strategies, devuelve
    los resultados.

    Stripping de trades antes de retornar: los trades pueden ser objetos
    no-picklables o muy pesados (equity_curve). Devolvemos solo metrics
    + count para minimizar IPC overhead. Si el caller necesita trades
    detallados, debe re-evaluar la strategy winner via Capa 1 después.
    """
    import asyncio as _aio
    from backend.backtest.config import BacktestConfig as _BC

    cfg = _BC(**config_dict)
    full = _aio.run(evaluate_strategies_from_cache(
        cache_path=cache_path_str,
        strategy_yaml_paths=strategy_paths_chunk,
        config=cfg,
        date_from=date_from,
        date_to=date_to,
    ))
    # Stripped output (sin trades pesados/no-picklables) para IPC eficiente
    stripped = {}
    for name, r in full.items():
        if "error" in r:
            stripped[name] = r
            continue
        stripped[name] = {
            "metrics": r["metrics"],
            "n_trades": len(r.get("trades", [])),
        }
    return stripped


def _chunkify(items: list, n_chunks: int) -> list[list]:
    """Divide items en n_chunks aproximadamente iguales."""
    if n_chunks <= 0:
        return [items]
    n = max(1, n_chunks)
    chunks: list[list] = [[] for _ in range(n)]
    for i, it in enumerate(items):
        chunks[i % n].append(it)
    return [c for c in chunks if c]


def evaluate_strategies_parallel(
    cache_path: str | Path,
    strategy_yaml_paths: list[str | Path],
    config,
    date_from: str | None = None,
    date_to: str | None = None,
    n_workers: int | None = None,
) -> dict[str, dict]:
    """Capa 3: evalúa N strategies usando multiprocessing.Pool.

    Para sweeps masivos (>50 strategies) donde un solo core satura. Cada
    worker carga su chunk de strategies + corre Capa 2 contra el cache.

    Args:
        cache_path: path al cache (file o directory).
        strategy_yaml_paths: lista de paths a YAMLs.
        config: BacktestConfig (será serializado via __dict__ a cada worker).
        date_from, date_to: filtros opcionales del cache.
        n_workers: cantidad de procesos. Default = max(1, cpu_count() - 1).

    Returns:
        Dict {strategy_name: {metrics, n_trades}}. Note: trades detallados
        NO se transfieren entre procesos (overhead IPC). Si necesitás trades
        de una strategy winner, re-evaluala con replay_strategy_from_cache.

    Fidelity: idéntico bit-exact a Capa 2 (cada worker es Capa 2 sobre un
    subset de strategies, no hay sharing de state entre strategies).

    Speedup esperado: ~N-1 cores (1 reservado para coordinación) sobre
    Capa 2 single-core, cuando el cuello de botella es per-strategy eval.
    """
    import multiprocessing as _mp
    import dataclasses as _dc
    if n_workers is None or n_workers <= 0:
        import os as _os
        n_workers = max(1, (_os.cpu_count() or 4) - 1)

    chunks = _chunkify([str(p) for p in strategy_yaml_paths], n_workers)
    cache_str = str(cache_path)
    cfg_dict = _dc.asdict(config) if _dc.is_dataclass(config) else dict(config.__dict__)

    logger.info(
        "Capa 3 parallel eval: %d strategies en %d chunks de ~%d, %d workers",
        len(strategy_yaml_paths), len(chunks),
        max(len(c) for c in chunks) if chunks else 0, n_workers,
    )

    args_list = [
        (cache_str, chunk, cfg_dict, date_from, date_to)
        for chunk in chunks
    ]

    merged: dict[str, dict] = {}
    with _mp.Pool(processes=n_workers) as pool:
        for partial in pool.starmap(_worker_eval_chunk, args_list):
            merged.update(partial)

    return merged

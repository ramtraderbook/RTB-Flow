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
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger(__name__)

CACHE_FORMAT_VERSION = 1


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


class CacheReader:
    """Lee el cache y expone iterador cronológico de eventos."""

    def __init__(self, cache_path: str | Path) -> None:
        self.cache_path = Path(cache_path)
        with gzip.open(self.cache_path, "rb") as fh:
            payload = pickle.load(fh)
        self.metadata: dict = payload["metadata"]
        self._events: list[dict] = payload["events"]

        if self.metadata.get("version") != CACHE_FORMAT_VERSION:
            raise ValueError(
                f"Cache version mismatch: file={self.metadata.get('version')} "
                f"expected={CACHE_FORMAT_VERSION}. Rebuild cache."
            )

    def iter_events(self) -> Iterator[dict]:
        """Iterador cronológico de eventos. El consumer despacha por tipo."""
        return iter(self._events)

    def __len__(self) -> int:
        return len(self._events)

    @property
    def code_hash(self) -> str:
        return self.metadata.get("code_hash", "unknown")

    def assert_compatible_code(self) -> None:
        """Warning si el cache fue construido con otro commit del código.

        No falla — el usuario decide si confiar en el cache. Pero logueamos
        loud para que no confunda resultados entre commits con cambios
        sensibles al pipeline de indicadores.
        """
        current = _git_short_sha()
        if current != self.code_hash and self.code_hash != "unknown":
            logger.warning(
                "Cache built with code_hash=%s, current=%s — pipeline puede "
                "haber cambiado. Considerar rebuild si los resultados se "
                "desvían.",
                self.code_hash, current,
            )


# ─── Cache replay entrypoint ───────────────────────────────────────────────

def _restore_registry_state(registry, snapshot: dict[str, dict[str, Any]], ts_ms: int) -> None:
    """Inyecta el snapshot cacheado en el registry.

    Reemplaza los _indicators de cada module por IndicatorValue wrappers
    construidos desde los valores cacheados. El signal_engine no nota la
    diferencia — lee via registry.get(module, name) que termina en
    module.get_value(name).
    """
    from backend.indicators.base import IndicatorValue
    for module_name, values in snapshot.items():
        module = registry.get_module(module_name)
        if module is None:
            continue
        for ind_name, value in values.items():
            module._indicators[ind_name] = IndicatorValue(
                name=ind_name,
                value=value,
                module=module_name,
                timestamp=float(ts_ms),
                timeframe=None,
                metadata={},
            )


async def replay_strategy_from_cache(
    cache_path: str | Path,
    strategy_yaml_path: str | Path,
    config,
) -> dict:
    """Evalúa una strategy contra un indicator stream cache pre-construido.

    Equivalente a BacktestReplay.run() pero skip TOTAL de process_trade_sync.
    Speedup esperado: 50-100x vs full replay para iteración de strategies.

    Args:
        cache_path: ruta al cache (.pkl.gz) generado por --build-cache
        strategy_yaml_path: ruta a un YAML de strategy (o directorio)
        config: BacktestConfig (initial_capital, leverage, etc.)

    Returns:
        Dict con metrics, trades, equity_curve — mismo shape que
        BacktestReplay.run().
    """
    import os
    from backend.backtest.replay import BacktestReplay
    from backend.backtest.simulator import TradeSimulator
    from backend.backtest.metrics import BacktestMetrics
    from backend.signals.engine import SignalEngine

    reader = CacheReader(cache_path)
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
        "Replaying strategy %s desde cache (%d events)",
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
            await registry.reset_daily()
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

"""Regresion (PR3 — design D5/D6): ``engine.clear_data()`` debe correr en
``finally``, no dentro de ``try``, en el loop de replay por dia compartido.

``nautilus_trader.BacktestEngine`` es inmutable / no monkeypatchable
internamente, por lo que el seam se testea con un motor FAKE duck-typed
(``FakeEngine``) en lugar de un replay real — corre en milisegundos, sin
nautilus, sin parquet.

Este test demuestra la DIVERGENCIA actual entre los dos builders:
- La CLI (``scripts/build_cache_nautilus.py::_build_chunk``) hoy llama
  ``engine.clear_data()`` DENTRO del ``try`` — si ``engine.run()`` lanza una
  excepcion a mitad de chunk, el dia siguiente hereda datos sucios del dia
  que fallo (CONTAMINACION).
- El facade (``backend_nautilus/backtest/nautilus_cache.py::build_nautilus_cache``)
  ya usa ``finally`` — comportamiento correcto.

El fix (``cache_build_core.replay_one_day``) estandariza ambos paths en
``finally``, eliminando la contaminacion.
"""
from __future__ import annotations

from dataclasses import dataclass

import pytest


class FakeEngine:
    """Motor duck-typed: implementa solo lo que ``replay_one_day``/el body
    viejo de la CLI necesitan (``add_data``, ``sort_data``, ``run``,
    ``clear_data``). ``run()`` lanza ``RuntimeError`` en la llamada numero
    ``fail_on_call`` para simular una excepcion a mitad de chunk.
    """

    def __init__(self, fail_on_call: int = 0):
        self.fail_on_call = fail_on_call
        self.calls = 0
        self.live_data: list = []  # datos agregados, NO limpiados hasta clear_data()
        self.snapshot_of_live_at_run: list[int] = []

    def add_data(self, data, sort: bool = False) -> None:
        self.live_data.append(data)

    def sort_data(self) -> None:
        pass

    def run(self, streaming: bool = True) -> None:
        self.calls += 1
        # snapshot ANTES de fallar — refleja cuantos "dias" de datos viven
        # en el motor en el momento en que arranca este run().
        self.snapshot_of_live_at_run.append(len(self.live_data))
        if self.calls == self.fail_on_call:
            raise RuntimeError("boom")

    def clear_data(self) -> None:
        self.live_data.clear()


class FakeSnapper:
    def __init__(self):
        self.clear_calls = 0

    def clear(self) -> None:
        self.clear_calls += 1


def _trade_ticks_from_df(df, instrument):
    return df


def _bars_from_df(df, instrument):
    return df


def _replay_try_based(*, engine, snapper, instrument, df, trade_ticks_from_df, bars_from_df):
    """Espejo EXACTO del body viejo de ``_build_chunk`` (CLI, pre-fix):
    ``engine.clear_data()`` esta DENTRO del ``try``, asi que si ``run()``
    lanza, ``clear_data()`` NUNCA se ejecuta para ese dia — el dato sucio
    queda viviendo en el engine para el dia siguiente.
    """
    try:
        engine.add_data(trade_ticks_from_df(df, instrument), sort=False)
        engine.add_data(bars_from_df(df, instrument), sort=False)
        engine.sort_data()
        snapper.clear()
        engine.run(streaming=True)
        engine.clear_data()
    except Exception as exc:
        return exc
    return None


def _two_day_chunk_days() -> list:
    return ["day1-df", "day2-df"]


class TestCurrentCliBehaviorIsContaminated:
    """Captura el bug ACTUAL antes del fix (design D5/3.0 — RED first)."""

    def test_try_based_clear_leaks_stale_data_into_next_day(self):
        engine = FakeEngine(fail_on_call=1)
        snapper = FakeSnapper()
        days = _two_day_chunk_days()

        # Dia 1: run() falla en la llamada 1 -> clear_data() salteado (try-based).
        err_day1 = _replay_try_based(
            engine=engine, snapper=snapper, instrument=None, df=days[0],
            trade_ticks_from_df=_trade_ticks_from_df, bars_from_df=_bars_from_df,
        )
        assert isinstance(err_day1, RuntimeError)
        # CONTAMINACION: live_data sigue teniendo los datos del dia 1 porque
        # clear_data() nunca corrio (estaba dentro del try, que abortó).
        assert len(engine.live_data) > 0, "Expected stale day-1 data to leak (current bug)"

        # Dia 2: run() NO falla esta vez (fail_on_call=1 ya se consumio).
        err_day2 = _replay_try_based(
            engine=engine, snapper=snapper, instrument=None, df=days[1],
            trade_ticks_from_df=_trade_ticks_from_df, bars_from_df=_bars_from_df,
        )
        assert err_day2 is None

        # snapshot_of_live_at_run[1] = cuantos "dias" de add_data() vivian en
        # el engine cuando arranco run() del dia 2. Con contaminacion, el dia 1
        # (2 add_data calls: ticks+bars) sigue ahi + los 2 add_data del dia 2
        # = 4. Sin contaminacion seria solo 2 (los del dia 2).
        assert engine.snapshot_of_live_at_run[1] == 4, (
            "Day 2's run() should see day-1's leaked add_data calls under the "
            "current try-based clear_data placement (contaminated)"
        )


class TestReplayOneDayFixesContamination:
    """Post-fix: ``cache_build_core.replay_one_day`` usa ``finally`` (design D5/3.2)."""

    def test_finally_based_clear_keeps_each_day_clean(self):
        from backend_nautilus.backtest.cache_build_core import replay_one_day

        engine = FakeEngine(fail_on_call=1)
        snapper = FakeSnapper()
        days = _two_day_chunk_days()

        outcome_day1 = replay_one_day(
            engine=engine, snapper=snapper, instrument=None, df=days[0],
            trade_ticks_from_df=_trade_ticks_from_df, bars_from_df=_bars_from_df,
        )
        assert outcome_day1.ok is False
        assert isinstance(outcome_day1.error, RuntimeError)
        # clear_data() corrio en finally a pesar de la excepcion -> sin contaminacion.
        assert engine.live_data == [], "finally-based clear_data must always run"

        outcome_day2 = replay_one_day(
            engine=engine, snapper=snapper, instrument=None, df=days[1],
            trade_ticks_from_df=_trade_ticks_from_df, bars_from_df=_bars_from_df,
        )
        assert outcome_day2.ok is True
        assert outcome_day2.error is None

        # Dia 2 ve EXACTAMENTE sus propios 2 add_data calls (ticks+bars), nada
        # del dia 1 que falló — la divergencia documentada vs el try-based body.
        assert engine.snapshot_of_live_at_run[1] == 2, (
            "Day 2's run() must see only its own data — no leaked day-1 state "
            "(this is the fix: clear_data() in finally on both paths)"
        )

    def test_current_contaminated_vs_fixed_clean_documents_the_divergence(self):
        """Misma config (fail_on_call=1, 2-day chunk) corrida por AMBOS caminos
        -> demuestra que ``current == contaminated`` y ``fixed == clean``.
        """
        from backend_nautilus.backtest.cache_build_core import replay_one_day

        days = _two_day_chunk_days()

        # Path A: try-based (current/buggy).
        engine_a = FakeEngine(fail_on_call=1)
        snapper_a = FakeSnapper()
        _replay_try_based(
            engine=engine_a, snapper=snapper_a, instrument=None, df=days[0],
            trade_ticks_from_df=_trade_ticks_from_df, bars_from_df=_bars_from_df,
        )
        _replay_try_based(
            engine=engine_a, snapper=snapper_a, instrument=None, df=days[1],
            trade_ticks_from_df=_trade_ticks_from_df, bars_from_df=_bars_from_df,
        )
        contaminated_day2_live_count = engine_a.snapshot_of_live_at_run[1]

        # Path B: finally-based (fixed).
        engine_b = FakeEngine(fail_on_call=1)
        snapper_b = FakeSnapper()
        replay_one_day(
            engine=engine_b, snapper=snapper_b, instrument=None, df=days[0],
            trade_ticks_from_df=_trade_ticks_from_df, bars_from_df=_bars_from_df,
        )
        replay_one_day(
            engine=engine_b, snapper=snapper_b, instrument=None, df=days[1],
            trade_ticks_from_df=_trade_ticks_from_df, bars_from_df=_bars_from_df,
        )
        clean_day2_live_count = engine_b.snapshot_of_live_at_run[1]

        assert contaminated_day2_live_count == 4  # 2 (day1 leak) + 2 (day2 own)
        assert clean_day2_live_count == 2  # only day2's own add_data calls
        assert contaminated_day2_live_count != clean_day2_live_count

    def test_happy_path_clear_data_runs_and_snapper_cleared_once(self):
        """Camino feliz (sin excepcion): clear_data() corre igual (en finally),
        snapper.clear() se llama una vez, outcome.ok es True. No debe haber
        cambio de comportamiento en el camino no-excepcional (spec: bit-exact).
        """
        from backend_nautilus.backtest.cache_build_core import replay_one_day

        engine = FakeEngine(fail_on_call=0)  # never fails
        snapper = FakeSnapper()

        outcome = replay_one_day(
            engine=engine, snapper=snapper, instrument=None, df="day1-df",
            trade_ticks_from_df=_trade_ticks_from_df, bars_from_df=_bars_from_df,
        )

        assert outcome.ok is True
        assert outcome.error is None
        assert outcome.ticks == len("day1-df")  # len(df) per design signature
        assert snapper.clear_calls == 1
        assert engine.live_data == []  # clear_data ran even on the happy path

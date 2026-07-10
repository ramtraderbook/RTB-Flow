"""Oráculo de fidelidad del reconstructor L2 (DepthL2Reconstructor).

Sintetiza fixtures Parquet con el schema EXACTO de DepthL2RawRecorder
(DIFF_COLS / CHECKPOINT_COLS) y valida que la reconstrucción del book coincida
con la verdad independiente (checkpoints capturados) y con cálculos a mano.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

import pandas as pd
import pytest

from backend.recorder.depth_l2_raw_recorder import CHECKPOINT_COLS, DIFF_COLS
from backend.recorder.depth_l2_reconstructor import (
    DepthL2Reconstructor,
    bucket_book,
    compute_mid,
)

# `backend.api.routes` instancia `backend.config.settings = Settings()` a nivel
# de módulo (import time), que requiere BINANCE_API_KEY/BINANCE_API_SECRET.
# Dummies inofensivos SOLO para poder importar `_reconstruct_depth_history_grid`
# y testearlo directamente (FIX 2 judgment-day: testear el helper REAL de la
# ruta, no una reimplementación inline del clamp).
os.environ.setdefault("BINANCE_API_KEY", "dummy")
os.environ.setdefault("BINANCE_API_SECRET", "dummy")

from backend.api.routes import _reconstruct_depth_history_grid  # noqa: E402

# Base UTC fija (2026-06-01 00:00:00Z) — todo el fixture cae en un solo día.
_BASE_MS = int(datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp() * 1000)


# ── Helpers de fixture ────────────────────────────────────────────────────────

def _raw_dirs(base_data_dir: str, symbol: str = "btcusdt") -> tuple[str, str]:
    root = os.path.join(base_data_dir, symbol, "depth_l2_raw")
    diff_dir = os.path.join(root, "diff")
    ckpt_dir = os.path.join(root, "checkpoint")
    os.makedirs(diff_dir, exist_ok=True)
    os.makedirs(ckpt_dir, exist_ok=True)
    return diff_dir, ckpt_dir


def _date_str(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def _write_diffs(diff_dir: str, diffs: list[dict]) -> None:
    """diffs: list de dicts con keys timestamp,U,u,pu,bids,asks.

    bids/asks son dicts {price: qty}. Se serializan como list-columns.
    """
    by_date: dict[str, list[dict]] = {}
    for d in diffs:
        row = {
            "timestamp": int(d["timestamp"]),
            "U": int(d["U"]),
            "u": int(d["u"]),
            "pu": int(d["pu"]),
            "bid_prices": [float(p) for p in d["bids"].keys()],
            "bid_qtys": [float(q) for q in d["bids"].values()],
            "ask_prices": [float(p) for p in d["asks"].keys()],
            "ask_qtys": [float(q) for q in d["asks"].values()],
        }
        by_date.setdefault(_date_str(row["timestamp"]), []).append(row)
    for date_str, rows in by_date.items():
        df = pd.DataFrame(rows, columns=DIFF_COLS)
        df.to_parquet(os.path.join(diff_dir, f"{date_str}.parquet"), compression="snappy", index=False)


def _write_checkpoints(ckpt_dir: str, checkpoints: list[dict]) -> None:
    """checkpoints: list de dicts con keys timestamp,last_u,bids,asks."""
    by_date: dict[str, list[dict]] = {}
    for c in checkpoints:
        bids = c["bids"]
        asks = c["asks"]
        # Convención del recorder: bids desc, asks asc.
        bid_items = sorted(bids.items(), key=lambda x: x[0], reverse=True)
        ask_items = sorted(asks.items(), key=lambda x: x[0])
        row = {
            "timestamp": int(c["timestamp"]),
            "bid_prices": [float(p) for p, _ in bid_items],
            "bid_qtys": [float(q) for _, q in bid_items],
            "ask_prices": [float(p) for p, _ in ask_items],
            "ask_qtys": [float(q) for _, q in ask_items],
            "last_u": int(c["last_u"]),
        }
        by_date.setdefault(_date_str(row["timestamp"]), []).append(row)
    for date_str, rows in by_date.items():
        df = pd.DataFrame(rows, columns=CHECKPOINT_COLS)
        df.to_parquet(os.path.join(ckpt_dir, f"{date_str}.parquet"), compression="snappy", index=False)


def _diff_row_from_fixture(d: dict) -> dict:
    """Convert a fixture diff dict ({bids: {p: q}}) into the DIFF_COLS row shape."""
    return {
        "timestamp": int(d["timestamp"]),
        "U": int(d["U"]),
        "u": int(d["u"]),
        "pu": int(d["pu"]),
        "bid_prices": [float(p) for p in d["bids"].keys()],
        "bid_qtys": [float(q) for q in d["bids"].values()],
        "ask_prices": [float(p) for p in d["asks"].keys()],
        "ask_qtys": [float(q) for q in d["asks"].values()],
    }


def _ckpt_row_from_fixture(c: dict) -> dict:
    """Convert a fixture checkpoint dict into the CHECKPOINT_COLS row shape."""
    bid_items = sorted(c["bids"].items(), key=lambda x: x[0], reverse=True)
    ask_items = sorted(c["asks"].items(), key=lambda x: x[0])
    return {
        "timestamp": int(c["timestamp"]),
        "bid_prices": [float(p) for p, _ in bid_items],
        "bid_qtys": [float(q) for _, q in bid_items],
        "ask_prices": [float(p) for p, _ in ask_items],
        "ask_qtys": [float(q) for _, q in ask_items],
        "last_u": int(c["last_u"]),
    }


def _write_shard(base_dir: str, rows: list[dict], cols: list[str],
                 name: str | None = None) -> str:
    """Write one shard parquet under `{base_dir}/{date}/` (per-flush layout).

    Default shard name follows the writer convention
    `{first_ts:013d}-{last_ts:013d}.{ns}.parquet`; pass `name` to override
    (e.g. to test unparseable/misnamed shards).
    """
    import time as _time

    assert rows, "a shard fixture needs at least one row"
    date_str = _date_str(rows[0]["timestamp"])
    day_dir = os.path.join(base_dir, date_str)
    os.makedirs(day_dir, exist_ok=True)
    if name is None:
        first_ts = min(r["timestamp"] for r in rows)
        last_ts = max(r["timestamp"] for r in rows)
        name = f"{first_ts:013d}-{last_ts:013d}.{_time.time_ns()}.parquet"
    path = os.path.join(day_dir, name)
    pd.DataFrame(rows, columns=cols).to_parquet(path, compression="snappy", index=False)
    return path


def _write_diff_shards(diff_dir: str, diffs: list[dict], shard_size: int) -> None:
    """Write fixture diffs as N shards of `shard_size` rows (per-flush layout)."""
    rows = [_diff_row_from_fixture(d) for d in diffs]
    for i in range(0, len(rows), shard_size):
        _write_shard(diff_dir, rows[i:i + shard_size], DIFF_COLS)


def _write_checkpoint_shards(ckpt_dir: str, checkpoints: list[dict], shard_size: int) -> None:
    rows = [_ckpt_row_from_fixture(c) for c in checkpoints]
    for i in range(0, len(rows), shard_size):
        _write_shard(ckpt_dir, rows[i:i + shard_size], CHECKPOINT_COLS)


def _apply_diffs_to_book(book_bids: dict, book_asks: dict, diffs: list[dict]) -> tuple[dict, dict]:
    """Verdad independiente: aplica diffs a un book (semántica absoluta)."""
    bids = dict(book_bids)
    asks = dict(book_asks)
    for d in diffs:
        for p, q in d["bids"].items():
            if q == 0:
                bids.pop(p, None)
            else:
                bids[p] = q
        for p, q in d["asks"].items():
            if q == 0:
                asks.pop(p, None)
            else:
                asks[p] = q
    return bids, asks


# ── Tests ─────────────────────────────────────────────────────────────────────

def test_checkpoint_to_checkpoint_fidelity(tmp_path):
    """CORE: reconstruir en CP_{n+1}.ts partiendo de CP_n + diffs == CP_{n+1}.

    Solo CP_n se persiste como checkpoint-semilla; CP_{n+1} se retiene en
    memoria como verdad independiente (no se escribe al parquet), de modo que
    la reconstrucción DEBE recorrer los diffs para llegar a él.
    """
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))

    cp_n_bids = {100_00.0: 1.0, 99_50.0: 2.0, 99_00.0: 3.0}
    cp_n_asks = {100_50.0: 1.5, 101_00.0: 2.5, 101_50.0: 3.5}
    cp_n_ts = _BASE_MS + 10_000
    cp_n_last_u = 1000

    # Cadena de diffs con secuencia Binance encadenada (pu = prev.u).
    diffs = [
        {"timestamp": cp_n_ts + 100, "U": 1001, "u": 1001, "pu": 1000,
         "bids": {99_50.0: 5.0}, "asks": {}},                      # update nivel
        {"timestamp": cp_n_ts + 250, "U": 1002, "u": 1002, "pu": 1001,
         "bids": {}, "asks": {100_50.0: 0.0}},                     # remove best ask
        {"timestamp": cp_n_ts + 400, "U": 1003, "u": 1004, "pu": 1002,
         "bids": {98_50.0: 4.0}, "asks": {102_00.0: 6.0}},         # nuevos niveles
        {"timestamp": cp_n_ts + 900, "U": 1005, "u": 1005, "pu": 1004,
         "bids": {99_00.0: 0.0}, "asks": {}},                      # remove bid
    ]
    cp_np1_ts = cp_n_ts + 1_000
    exp_bids, exp_asks = _apply_diffs_to_book(cp_n_bids, cp_n_asks, diffs)

    _write_checkpoints(ckpt_dir, [
        {"timestamp": cp_n_ts, "last_u": cp_n_last_u, "bids": cp_n_bids, "asks": cp_n_asks},
    ])
    _write_diffs(diff_dir, diffs)

    r = DepthL2Reconstructor(data_dir=str(tmp_path), symbol="btcusdt")
    r.load(cp_n_ts, cp_np1_ts)
    book = r.reconstruct_book_at(cp_np1_ts)

    assert book["bids"] == exp_bids
    assert book["asks"] == exp_asks
    assert book["gap"] is False
    assert book["checkpoint_ts"] == cp_n_ts


def test_diff_application_semantics(tmp_path):
    """qty==0 elimina; qty>0 set/update; precio nuevo agrega nivel."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 5_000
    cp_bids = {100_00.0: 1.0, 99_00.0: 2.0}
    cp_asks = {101_00.0: 1.0}

    diffs = [
        {"timestamp": cp_ts + 100, "U": 11, "u": 11, "pu": 10,
         "bids": {100_00.0: 0.0,          # elimina
                  99_00.0: 7.5,           # update
                  98_00.0: 4.0},          # agrega nuevo
         "asks": {102_00.0: 2.0}},        # agrega nuevo ask
    ]
    _write_checkpoints(ckpt_dir, [{"timestamp": cp_ts, "last_u": 10, "bids": cp_bids, "asks": cp_asks}])
    _write_diffs(diff_dir, diffs)

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(cp_ts, cp_ts + 1_000)
    book = r.reconstruct_book_at(cp_ts + 500)

    assert 100_00.0 not in book["bids"]           # eliminado
    assert book["bids"][99_00.0] == 7.5           # actualizado
    assert book["bids"][98_00.0] == 4.0           # agregado
    assert book["asks"][101_00.0] == 1.0          # intacto
    assert book["asks"][102_00.0] == 2.0          # agregado


def test_last_u_guard_no_double_count(tmp_path):
    """Un diff con u <= checkpoint.last_u al mismo ms NO se re-aplica."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 3_000
    cp_last_u = 500
    # Book ya tiene el nivel plegado (qty 9.0 en 100_00).
    cp_bids = {100_00.0: 9.0}
    cp_asks = {101_00.0: 1.0}

    diffs = [
        # Ya plegado (u == last_u, mismo ms): si se re-aplicara, pisaría 9.0 -> 1.0.
        {"timestamp": cp_ts, "U": 500, "u": 500, "pu": 499,
         "bids": {100_00.0: 1.0}, "asks": {}},
        # Posterior legítimo (u > last_u).
        {"timestamp": cp_ts + 200, "U": 501, "u": 501, "pu": 500,
         "bids": {99_00.0: 3.0}, "asks": {}},
    ]
    _write_checkpoints(ckpt_dir, [{"timestamp": cp_ts, "last_u": cp_last_u, "bids": cp_bids, "asks": cp_asks}])
    _write_diffs(diff_dir, diffs)

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(cp_ts, cp_ts + 1_000)
    book = r.reconstruct_book_at(cp_ts + 500)

    assert book["bids"][100_00.0] == 9.0   # NO pisado por el diff plegado
    assert book["bids"][99_00.0] == 3.0    # el posterior sí se aplicó
    assert book["gap"] is False


def test_gap_detection(tmp_path):
    """pu != previous.u (y pu != -1) marca gap=True."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 2_000
    cp_bids = {100_00.0: 1.0}
    cp_asks = {101_00.0: 1.0}

    diffs = [
        {"timestamp": cp_ts + 100, "U": 21, "u": 21, "pu": 20,
         "bids": {100_00.0: 2.0}, "asks": {}},
        # QUIEBRE: pu (99) != prev.u (21).
        {"timestamp": cp_ts + 200, "U": 30, "u": 30, "pu": 99,
         "bids": {100_00.0: 3.0}, "asks": {}},
    ]
    _write_checkpoints(ckpt_dir, [{"timestamp": cp_ts, "last_u": 20, "bids": cp_bids, "asks": cp_asks}])
    _write_diffs(diff_dir, diffs)

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(cp_ts, cp_ts + 1_000)
    book = r.reconstruct_book_at(cp_ts + 500)

    assert book["gap"] is True


def test_reconstruct_partial_between_checkpoints(tmp_path):
    """Target entre dos checkpoints → aplicación parcial, book a mano."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 7_000
    cp_bids = {100_00.0: 1.0, 99_00.0: 2.0}
    cp_asks = {101_00.0: 1.0}

    diffs = [
        {"timestamp": cp_ts + 100, "U": 61, "u": 61, "pu": 60,
         "bids": {100_00.0: 5.0}, "asks": {}},
        {"timestamp": cp_ts + 300, "U": 62, "u": 62, "pu": 61,
         "bids": {99_00.0: 0.0}, "asks": {}},        # este NO debe aplicarse a target=+200
        {"timestamp": cp_ts + 500, "U": 63, "u": 63, "pu": 62,
         "bids": {}, "asks": {101_00.0: 9.0}},
    ]
    _write_checkpoints(ckpt_dir, [{"timestamp": cp_ts, "last_u": 60, "bids": cp_bids, "asks": cp_asks}])
    _write_diffs(diff_dir, diffs)

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(cp_ts, cp_ts + 1_000)
    book = r.reconstruct_book_at(cp_ts + 200)   # solo el primer diff

    assert book["bids"] == {100_00.0: 5.0, 99_00.0: 2.0}
    assert book["asks"] == {101_00.0: 1.0}


def test_iter_grid_buckets_mid_and_walk_forward_fidelity(tmp_path):
    """Grilla: buckets suman por lado, mid del book crudo, y el walk-forward
    incremental produce EXACTAMENTE los mismos books que reconstruct_book_at."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 1_000
    cp_bids = {100_20.0: 1.0, 100_10.0: 2.0, 99_90.0: 3.0}
    cp_asks = {100_50.0: 1.0, 100_60.0: 2.0, 101_10.0: 4.0}

    diffs = [
        {"timestamp": cp_ts + 500, "U": 71, "u": 71, "pu": 70,
         "bids": {100_20.0: 5.0}, "asks": {}},
        {"timestamp": cp_ts + 1_500, "U": 72, "u": 72, "pu": 71,
         "bids": {99_90.0: 0.0}, "asks": {100_50.0: 8.0}},
        {"timestamp": cp_ts + 2_500, "U": 73, "u": 73, "pu": 72,
         "bids": {98_00.0: 6.0}, "asks": {}},
    ]
    # Segundo checkpoint más adelante → fuerza re-seed en la grilla.
    cp2_ts = cp_ts + 3_000
    cp2_bids, cp2_asks = _apply_diffs_to_book(cp_bids, cp_asks, diffs)
    _write_checkpoints(ckpt_dir, [
        {"timestamp": cp_ts, "last_u": 70, "bids": cp_bids, "asks": cp_asks},
        {"timestamp": cp2_ts, "last_u": 73, "bids": cp2_bids, "asks": cp2_asks},
    ])
    _write_diffs(diff_dir, diffs)

    bucket_size = 100.0
    start = cp_ts
    end = cp_ts + 4_000
    interval = 1_000

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(start, end)
    grid = r.iter_reconstructed_grid(start, end, interval, bucket_size)

    # Fidelidad optimización vs. path naive: cada columna == reconstruct_book_at.
    for col in grid:
        ref = r.reconstruct_book_at(col["ts"])
        assert col["mid"] == compute_mid(ref["bids"], ref["asks"]), f"mid mismatch @ {col['ts']}"
        assert col["buckets"] == bucket_book(ref["bids"], ref["asks"], bucket_size), (
            f"buckets mismatch @ {col['ts']}"
        )
        assert col["gap"] == ref["gap"], f"gap mismatch @ {col['ts']}"

    # Sanity manual sobre la primera columna (solo checkpoint, sin diffs).
    first = grid[0]
    # bid buckets: floor a 100 → 100_00 (100_20 y 100_10) suma 1+2=3; 99_00 (99_90)=3.
    assert first["buckets"][100_00.0]["bid"] == pytest.approx(3.0)
    assert first["buckets"][99_00.0]["bid"] == pytest.approx(3.0)
    # ask buckets: 100_00 (100_50,100_60)=1+2=3; 101_00 (101_10)=4.
    assert first["buckets"][100_00.0]["ask"] == pytest.approx(3.0)
    assert first["buckets"][101_00.0]["ask"] == pytest.approx(4.0)
    # mid crudo = (best_bid 100_20 + best_ask 100_50)/2.
    assert first["mid"] == pytest.approx((100_20.0 + 100_50.0) / 2.0)


def test_gap_on_first_diff_after_checkpoint(tmp_path):
    """FIX C1: si el PRIMER diff tras el checkpoint rompe la secuencia contra
    el `last_u` del checkpoint (no contra otro diff), debe marcar gap=True.

    Antes del fix, `prev_u` arrancaba en None y el guard de gap se saltaba
    para el primer diff aplicado — un checkpoint con last_u=500 seguido de un
    único diff con u=1000/pu=999 (perdiendo 501-999) reportaba gap:false
    silenciosamente. Este test FALLA contra el código pre-fix (gap queda
    False) y PASA post-fix (prev_u sembrado desde cp['last_u']).
    """
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 4_000
    cp_last_u = 500
    cp_bids = {100_00.0: 1.0}
    cp_asks = {101_00.0: 1.0}

    diffs = [
        # Quiebre real: pu=999 != cp.last_u=500 — se perdieron los diffs 501-999.
        {"timestamp": cp_ts + 100, "U": 1000, "u": 1000, "pu": 999,
         "bids": {100_00.0: 2.0}, "asks": {}},
    ]
    _write_checkpoints(ckpt_dir, [{"timestamp": cp_ts, "last_u": cp_last_u, "bids": cp_bids, "asks": cp_asks}])
    _write_diffs(diff_dir, diffs)

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(cp_ts, cp_ts + 1_000)
    book = r.reconstruct_book_at(cp_ts + 500)

    assert book["gap"] is True


def test_gap_on_first_diff_after_checkpoint_via_grid(tmp_path):
    """Mismo escenario que arriba pero a través de `iter_reconstructed_grid`
    (walk-forward incremental) — la(s) columna(s) posteriores al re-seed
    deben heredar gap=True."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 4_000
    cp_last_u = 500
    cp_bids = {100_00.0: 1.0}
    cp_asks = {101_00.0: 1.0}

    diffs = [
        {"timestamp": cp_ts + 100, "U": 1000, "u": 1000, "pu": 999,
         "bids": {100_00.0: 2.0}, "asks": {}},
    ]
    _write_checkpoints(ckpt_dir, [{"timestamp": cp_ts, "last_u": cp_last_u, "bids": cp_bids, "asks": cp_asks}])
    _write_diffs(diff_dir, diffs)

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(cp_ts, cp_ts + 1_000)
    grid = r.iter_reconstructed_grid(cp_ts, cp_ts + 1_000, 100, 100.0)

    # Las columnas en/después de que el diff con el quiebre se aplicó (ts >=
    # cp_ts + 100) deben reportar gap=True.
    post_diff_cols = [c for c in grid if c["ts"] >= cp_ts + 100]
    assert len(post_diff_cols) > 0
    assert all(c["gap"] is True for c in post_diff_cols)


def test_no_false_positive_gap_on_clean_first_diff(tmp_path):
    """Caso limpio: el primer diff tras el checkpoint SÍ encadena con
    last_u (pu == last_u) → gap debe seguir False (no falso positivo tras
    el fix C1)."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 4_000
    cp_last_u = 500
    cp_bids = {100_00.0: 1.0}
    cp_asks = {101_00.0: 1.0}

    diffs = [
        {"timestamp": cp_ts + 100, "U": 501, "u": 501, "pu": 500,
         "bids": {100_00.0: 2.0}, "asks": {}},
    ]
    _write_checkpoints(ckpt_dir, [{"timestamp": cp_ts, "last_u": cp_last_u, "bids": cp_bids, "asks": cp_asks}])
    _write_diffs(diff_dir, diffs)

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(cp_ts, cp_ts + 1_000)
    book = r.reconstruct_book_at(cp_ts + 500)

    assert book["gap"] is False


def test_stale_checkpoint_beyond_lookback_not_loaded(tmp_path):
    """FIX W1/W2: un checkpoint más viejo que CHECKPOINT_LOOKBACK_MS respecto
    de `start_ts_ms` (recorder detenido) NO se carga como semilla — evita
    servir un book día-viejo como `available:true, gap:false`."""
    from backend.recorder.depth_l2_reconstructor import CHECKPOINT_LOOKBACK_MS

    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    window_start = _BASE_MS + 50_000_000  # bien entrado el mismo día sintético
    stale_ts = window_start - CHECKPOINT_LOOKBACK_MS - 60_000  # 1 min más viejo que el lookback

    _write_checkpoints(ckpt_dir, [
        {"timestamp": stale_ts, "last_u": 10, "bids": {100_00.0: 1.0}, "asks": {101_00.0: 1.0}},
    ])

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(window_start, window_start + 60_000)

    assert r.checkpoint_count == 0
    grid = r.iter_reconstructed_grid(window_start, window_start + 60_000, 30_000, 100.0)
    assert all(c["buckets"] == {} and c["mid"] is None for c in grid)


def test_last_data_ts_property(tmp_path):
    """`last_data_ts` == máximo timestamp entre todos los diffs y checkpoints
    cargados; -1 cuando no hay nada cargado (directorio inexistente)."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 6_000
    cp_bids = {100_00.0: 1.0}
    cp_asks = {101_00.0: 1.0}

    diffs = [
        {"timestamp": cp_ts + 100, "U": 81, "u": 81, "pu": 80,
         "bids": {100_00.0: 2.0}, "asks": {}},
        {"timestamp": cp_ts + 700, "U": 82, "u": 82, "pu": 81,
         "bids": {99_00.0: 3.0}, "asks": {}},
    ]
    _write_checkpoints(ckpt_dir, [{"timestamp": cp_ts, "last_u": 80, "bids": cp_bids, "asks": cp_asks}])
    _write_diffs(diff_dir, diffs)

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(cp_ts, cp_ts + 5_000)

    # Máximo entre el último diff (cp_ts+700) y el checkpoint (cp_ts).
    expected_max = max(cp_ts, cp_ts + 100, cp_ts + 700)
    assert r.last_data_ts == expected_max

    # Nada cargado → -1.
    r_empty = DepthL2Reconstructor(data_dir=str(tmp_path / "nope"))
    r_empty.load(_BASE_MS, _BASE_MS + 10_000)
    assert r_empty.last_data_ts == -1


def test_last_data_ts_checkpoint_only(tmp_path):
    """`last_data_ts` == ts del checkpoint cuando no hay diffs posteriores."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 6_000
    _write_checkpoints(ckpt_dir, [
        {"timestamp": cp_ts, "last_u": 80, "bids": {100_00.0: 1.0}, "asks": {101_00.0: 1.0}},
    ])

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(cp_ts, cp_ts + 5_000)
    assert r.last_data_ts == cp_ts


def test_frozen_tail_clamp_at_reconstructor_level(tmp_path):
    """Frozen-tail: al recortar la grilla a `last_data_ts`, ninguna columna
    emitida cae más allá del último dato real; y un hueco genuinamente quieto
    ANTES de `last_data_ts` sí se sigue emitiendo (quieto ≠ frozen-tail)."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 1_000
    cp_bids = {100_00.0: 1.0, 99_00.0: 2.0}
    cp_asks = {101_00.0: 1.0}

    # Dos diffs cercanos al inicio, luego un largo silencio (book quieto real)
    # hasta last_data_ts. Nada de datos después de last_data_ts.
    diffs = [
        {"timestamp": cp_ts + 500, "U": 91, "u": 91, "pu": 90,
         "bids": {100_00.0: 5.0}, "asks": {}},
        {"timestamp": cp_ts + 1_500, "U": 92, "u": 92, "pu": 91,
         "bids": {99_00.0: 7.0}, "asks": {}},
    ]
    last_data_ts = cp_ts + 1_500
    _write_checkpoints(ckpt_dir, [{"timestamp": cp_ts, "last_u": 90, "bids": cp_bids, "asks": cp_asks}])
    _write_diffs(diff_dir, diffs)

    interval = 1_000
    # end_ms bien por delante del último dato (simula `end = NOW` con buffer en
    # memoria sin flushear).
    end_ms = last_data_ts + 10_000

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(cp_ts, end_ms)

    assert r.last_data_ts == last_data_ts

    # Grilla SIN recorte: llega hasta end_ms → columnas congeladas más allá del
    # último dato (repiten el último book conocido con gap=False).
    unclamped = r.iter_reconstructed_grid(cp_ts, end_ms, interval, 100.0)
    assert any(c["ts"] > last_data_ts for c in unclamped)  # existe cola congelada

    # Grilla RECORTADA a last_data_ts (lógica del helper `_reconstruct_*`):
    effective_end = min(end_ms, r.last_data_ts)
    clamped = r.iter_reconstructed_grid(cp_ts, effective_end, interval, 100.0)

    # Ninguna columna más allá del último dato real.
    assert clamped, "debe emitir columnas dentro del rango de datos"
    assert all(c["ts"] <= last_data_ts for c in clamped)

    # El hueco quieto ANTES de last_data_ts se sigue emitiendo: hay columnas
    # entre el último diff y last_data_ts con book poblado (no vacío, no droppeado).
    # (cp_ts+1_500 es el último diff y coincide con last_data_ts en este fixture;
    # comprobamos que las columnas intermedias del silencio inicial existen y
    # tienen buckets.)
    assert all(c["buckets"] for c in clamped), "columnas quietas dentro del rango no se droppean"


def test_route_helper_clamps_live_query_to_last_data_ts(tmp_path):
    """FIX 2 (judgment-day): testear `_reconstruct_depth_history_grid` REAL
    (el que usa la ruta), no una reimplementación inline. Query LIVE
    (`clamp_to_last_data=True`) con `end_ms` bien por delante del último dato
    real → la cola congelada se recorta: ninguna columna emitida cae más
    allá de `last_data_ts`."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 1_000
    cp_bids = {100_00.0: 1.0, 99_00.0: 2.0}
    cp_asks = {101_00.0: 1.0}

    diffs = [
        {"timestamp": cp_ts + 500, "U": 91, "u": 91, "pu": 90,
         "bids": {100_00.0: 5.0}, "asks": {}},
        {"timestamp": cp_ts + 1_500, "U": 92, "u": 92, "pu": 91,
         "bids": {99_00.0: 7.0}, "asks": {}},
    ]
    last_data_ts = cp_ts + 1_500
    _write_checkpoints(ckpt_dir, [{"timestamp": cp_ts, "last_u": 90, "bids": cp_bids, "asks": cp_asks}])
    _write_diffs(diff_dir, diffs)

    interval = 1_000
    end_ms = last_data_ts + 10_000  # simula `end = now()` con buffer sin flushear

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    columns = _reconstruct_depth_history_grid(r, cp_ts, end_ms, interval, 100.0, clamp_to_last_data=True)

    assert columns, "debe emitir columnas dentro del rango de datos"
    assert all(c["ts"] <= last_data_ts for c in columns), "frozen tail no recortada"


def test_route_helper_does_not_clamp_explicit_past_end(tmp_path):
    """FIX 1: query con `end` EXPLÍCITO (histórica) — `clamp_to_last_data=False`
    — NO debe recortarse contra `last_data_ts` aunque haya datos flusheados
    hasta ese `end_ms` exacto. La última columna debe llegar hasta `end_ms`
    (o el último sample <= end_ms), no quedarse recortada por debajo."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    cp_ts = _BASE_MS + 1_000
    cp_bids = {100_00.0: 1.0}
    cp_asks = {101_00.0: 1.0}

    diffs = [
        {"timestamp": cp_ts + 500, "U": 91, "u": 91, "pu": 90,
         "bids": {100_00.0: 5.0}, "asks": {}},
        {"timestamp": cp_ts + 3_000, "U": 92, "u": 92, "pu": 91,
         "bids": {99_00.0: 7.0}, "asks": {}},
    ]
    # Hay dato grabado hasta cp_ts + 3_000 — más allá del end_ms pedido.
    _write_checkpoints(ckpt_dir, [{"timestamp": cp_ts, "last_u": 90, "bids": cp_bids, "asks": cp_asks}])
    _write_diffs(diff_dir, diffs)

    interval = 1_000
    end_ms = cp_ts + 2_000  # explícito, bien por detrás del último dato en disco

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    columns = _reconstruct_depth_history_grid(r, cp_ts, end_ms, interval, 100.0, clamp_to_last_data=False)

    assert columns, "la ventana histórica explícita no debe vaciarse"
    last_ts = columns[-1]["ts"]
    # Sin clamp, la última columna debe llegar hasta `end_ms` (el sample grid
    # cae exactamente en end_ms con interval=1000 alineado a cp_ts).
    assert last_ts == end_ms, f"la query histórica explícita se recortó por debajo de end_ms ({last_ts} != {end_ms})"


def test_route_helper_empty_when_only_stale_lookback_seed(tmp_path):
    """`last_data_ts < start_ms` (solo hay un checkpoint-semilla dentro del
    `CHECKPOINT_LOOKBACK_MS` pero ANTES de la ventana pedida, ningún dato
    dentro/después de ella) — query LIVE (`clamp_to_last_data=True`) → el
    helper retorna `[]` (nada fresco que servir)."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    stale_ts = _BASE_MS  # bien antes de la ventana pedida (pero dentro del lookback)

    _write_checkpoints(ckpt_dir, [
        {"timestamp": stale_ts, "last_u": 10, "bids": {100_00.0: 1.0}, "asks": {101_00.0: 1.0}},
    ])

    start_ms = stale_ts + 100_000
    end_ms = start_ms + 60_000

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    columns_live = _reconstruct_depth_history_grid(r, start_ms, end_ms, 30_000, 100.0, clamp_to_last_data=True)
    assert columns_live == [], "clamp LIVE debe vaciar cuando el único dato es más viejo que la ventana"


# ── Sharded per-flush layout (dual-read: legacy day file + shard dirs) ───────

def _synthetic_day() -> tuple[list[dict], list[dict], int, int]:
    """Synthetic day: same-ms diff bursts + checkpoints incl. a legacy last_u=-1
    row. Returns (diffs, checkpoints, window_start, window_end)."""
    t0 = _BASE_MS + 10_000
    diffs = [
        # Same-ms burst at t0+100 (three chained diffs sharing one wall-clock ms).
        {"timestamp": t0 + 100, "U": 101, "u": 101, "pu": 100,
         "bids": {100_00.0: 2.0}, "asks": {}},
        {"timestamp": t0 + 100, "U": 102, "u": 102, "pu": 101,
         "bids": {99_50.0: 1.5}, "asks": {101_50.0: 0.5}},
        {"timestamp": t0 + 100, "U": 103, "u": 103, "pu": 102,
         "bids": {}, "asks": {101_00.0: 0.0}},
        {"timestamp": t0 + 600, "U": 104, "u": 105, "pu": 103,
         "bids": {99_00.0: 4.0}, "asks": {102_00.0: 6.0}},
        # Another same-ms burst later.
        {"timestamp": t0 + 1_200, "U": 106, "u": 106, "pu": 105,
         "bids": {100_00.0: 0.0}, "asks": {}},
        {"timestamp": t0 + 1_200, "U": 107, "u": 107, "pu": 106,
         "bids": {98_50.0: 3.0}, "asks": {}},
        {"timestamp": t0 + 2_000, "U": 108, "u": 108, "pu": 107,
         "bids": {}, "asks": {101_50.0: 9.0}},
    ]
    checkpoints = [
        # Legacy checkpoint without sequence info (last_u = -1 sentinel).
        {"timestamp": t0, "last_u": -1,
         "bids": {100_00.0: 1.0, 99_50.0: 2.0}, "asks": {101_00.0: 1.0, 101_50.0: 2.0}},
        # Proper checkpoint mid-window, folded up to u=105.
        {"timestamp": t0 + 1_000, "last_u": 105,
         "bids": {100_00.0: 2.0, 99_50.0: 1.5, 99_00.0: 4.0},
         "asks": {101_50.0: 0.5, 102_00.0: 6.0}},
    ]
    return diffs, checkpoints, t0, t0 + 3_000


def _reconstruction_outputs(data_dir: str, start: int, end: int) -> dict:
    """Full reader-visible output set for a dataset (for dict-equality checks)."""
    r = DepthL2Reconstructor(data_dir=data_dir, symbol="btcusdt")
    r.load(start, end)
    return {
        "books": {ts: r.reconstruct_book_at(ts) for ts in range(start, end + 1, 500)},
        "grid": r.iter_reconstructed_grid(start, end, 500, 100.0),
        "diff_count": r.diff_count,
        "checkpoint_count": r.checkpoint_count,
        "last_data_ts": r.last_data_ts,
    }


def test_load_reads_shard_dir_layout(tmp_path):
    """Shard-only layout (`{side}/{date}/{first}-{last}.{ns}.parquet`) is read
    and reconstructs identically to the manually applied truth."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    diffs, checkpoints, start, end = _synthetic_day()

    _write_diff_shards(diff_dir, diffs, shard_size=2)
    _write_checkpoint_shards(ckpt_dir, checkpoints, shard_size=1)

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(start, end)
    assert r.diff_count == len(diffs)
    assert r.checkpoint_count == len(checkpoints)

    book = r.reconstruct_book_at(end)
    cp = checkpoints[1]
    tail = [d for d in diffs if d["u"] > cp["last_u"]]
    exp_bids, exp_asks = _apply_diffs_to_book(cp["bids"], cp["asks"], tail)
    assert book["bids"] == exp_bids
    assert book["asks"] == exp_asks
    assert book["gap"] is False
    assert book["checkpoint_ts"] == cp["timestamp"]


def test_equivalence_legacy_vs_shards_vs_mixed(tmp_path):
    """KEY equivalence/determinism test: the same synthetic day materialized as
    (a) one legacy day file, (b) N shards from repeated small flushes, and
    (c) mixed legacy + shards MUST produce dict-equal (bit-identical floats)
    `reconstruct_book_at` and `iter_reconstructed_grid` outputs, including
    `gap` and `checkpoint_ts`."""
    diffs, checkpoints, start, end = _synthetic_day()

    # (a) Legacy: single day file per side.
    dir_a = tmp_path / "a"
    diff_a, ckpt_a = _raw_dirs(str(dir_a))
    _write_diffs(diff_a, diffs)
    _write_checkpoints(ckpt_a, checkpoints)

    # (b) Sharded: repeated small flushes (shards of 2 diffs / 1 checkpoint).
    dir_b = tmp_path / "b"
    diff_b, ckpt_b = _raw_dirs(str(dir_b))
    _write_diff_shards(diff_b, diffs, shard_size=2)
    _write_checkpoint_shards(ckpt_b, checkpoints, shard_size=1)

    # (c) Mixed: first half frozen in a legacy day file (deploy-day scenario),
    # rest as shards in the day dir.
    dir_c = tmp_path / "c"
    diff_c, ckpt_c = _raw_dirs(str(dir_c))
    _write_diffs(diff_c, diffs[:4])
    _write_diff_shards(diff_c, diffs[4:], shard_size=2)
    _write_checkpoints(ckpt_c, checkpoints[:1])
    _write_checkpoint_shards(ckpt_c, checkpoints[1:], shard_size=1)

    out_a = _reconstruction_outputs(str(dir_a), start, end)
    out_b = _reconstruction_outputs(str(dir_b), start, end)
    out_c = _reconstruction_outputs(str(dir_c), start, end)

    assert out_a == out_b
    assert out_a == out_c


def test_read_time_dedup_of_duplicated_diff_rows_no_false_gap(tmp_path):
    """A diff row duplicated across shards (requeue-after-partial-failure) is
    idempotent for book state but would falsely trip the gap flag (its `pu`
    can't match the previous copy's `u`). Read-time dedup on (ts,U,u,pu) must
    make the duplicated dataset reconstruct EXACTLY like the clean one,
    with gap=False."""
    diffs, checkpoints, start, end = _synthetic_day()

    dir_clean = tmp_path / "clean"
    diff_cl, ckpt_cl = _raw_dirs(str(dir_clean))
    _write_diff_shards(diff_cl, diffs, shard_size=3)
    _write_checkpoint_shards(ckpt_cl, checkpoints, shard_size=1)

    dir_dup = tmp_path / "dup"
    diff_du, ckpt_du = _raw_dirs(str(dir_dup))
    _write_diff_shards(diff_du, diffs, shard_size=3)
    _write_checkpoint_shards(ckpt_du, checkpoints, shard_size=1)
    # Re-persisted batch: rows 2..4 duplicated in an extra shard (as a failed
    # write's requeue would re-flush them), plus a duplicated checkpoint.
    _write_diff_shards(diff_du, diffs[2:5], shard_size=3)
    _write_checkpoint_shards(ckpt_du, checkpoints[1:], shard_size=1)

    out_clean = _reconstruction_outputs(str(dir_clean), start, end)
    out_dup = _reconstruction_outputs(str(dir_dup), start, end)

    assert out_dup == out_clean
    assert all(book["gap"] is False for book in out_dup["books"].values())
    assert all(col["gap"] is False for col in out_dup["grid"])


def test_shard_filename_pruning_skips_disjoint_ranges_and_reads_unparseable(tmp_path):
    """Shards whose filename ts-range is disjoint from the query window are
    pruned WITHOUT opening them; shards with unparseable names are read anyway
    (the parquet-level predicate pushdown still bounds their rows)."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    diffs, checkpoints, start, end = _synthetic_day()
    _write_checkpoint_shards(ckpt_dir, checkpoints, shard_size=1)

    in_window = [_diff_row_from_fixture(d) for d in diffs[:3]]
    _write_shard(diff_dir, in_window, DIFF_COLS)

    # Unparseable name → must still be read (rows are inside the window).
    extra = [_diff_row_from_fixture(d) for d in diffs[3:4]]
    _write_shard(diff_dir, extra, DIFF_COLS, name="not-a-range.parquet")

    # Well-formed name CLAIMING a range far after the window, but containing an
    # in-window poison row: filename pruning must skip it without opening.
    poison = [_diff_row_from_fixture({
        "timestamp": diffs[0]["timestamp"], "U": 999, "u": 999, "pu": 1,
        "bids": {1.0: 1.0}, "asks": {},
    })]
    far = end + 100_000_000
    _write_shard(diff_dir, poison, DIFF_COLS,
                 name=f"{far:013d}-{far + 1:013d}.1.parquet")

    # Atomic-write temp files inside the day dir are never read.
    _write_shard(diff_dir, poison, DIFF_COLS, name="tmpabcd.parquet")

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(start, end)

    assert r.diff_count == 4  # 3 shard rows + 1 unparseable-name row; no poison
    assert all(d["u"] != 999 for d in r._diffs)


def test_corrupt_shard_is_skipped_with_warning_not_fatal(tmp_path):
    """A corrupt shard file inside a day dir degrades gracefully (skipped with
    a warning), preserving `_read_parquet_safe` semantics per file."""
    diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
    diffs, checkpoints, start, end = _synthetic_day()
    _write_checkpoint_shards(ckpt_dir, checkpoints, shard_size=1)
    _write_diff_shards(diff_dir, diffs, shard_size=len(diffs))

    day_dir = os.path.join(diff_dir, _date_str(start))
    with open(os.path.join(day_dir, f"{start:013d}-{start:013d}.9.parquet"), "wb") as f:
        f.write(b"garbage not parquet")

    r = DepthL2Reconstructor(data_dir=str(tmp_path))
    r.load(start, end)  # must not raise
    assert r.diff_count == len(diffs)
    assert r.reconstruct_book_at(end)["gap"] is False


def test_missing_data_graceful(tmp_path):
    """Directorio inexistente → book vacío, sin excepción."""
    r = DepthL2Reconstructor(data_dir=str(tmp_path / "nope"), symbol="btcusdt")
    r.load(_BASE_MS, _BASE_MS + 10_000)

    book = r.reconstruct_book_at(_BASE_MS + 5_000)
    assert book["bids"] == {}
    assert book["asks"] == {}
    assert book["checkpoint_ts"] == -1
    assert book["gap"] is False

    grid = r.iter_reconstructed_grid(_BASE_MS, _BASE_MS + 3_000, 1_000, 100.0)
    assert len(grid) == 4
    assert all(c["buckets"] == {} and c["mid"] is None for c in grid)


def test_read_dedup_logs_divergent_payload_duplicates(tmp_path, caplog):
    """W14: el dedup en lectura (keep-first) debe LOGUEAR cuando el duplicado
    descartado tiene un payload DISTINTO al conservado — un requeue exacto es
    benigno, pero payloads distintos bajo la misma identidad son pérdida
    silenciosa de información. La semántica keep-first NO cambia."""
    import logging

    base = os.path.join(str(tmp_path), "btcusdt", "depth_l2_raw")
    diff_dir = os.path.join(base, "diff")
    ts = _BASE_MS + 1_000

    def _row(bid_qty: float) -> dict:
        return {
            "timestamp": ts, "U": 10, "u": 10, "pu": 9,
            "bid_prices": [100.0], "bid_qtys": [bid_qty],
            "ask_prices": [], "ask_qtys": [],
        }

    _write_shard(diff_dir, [_row(1.0)], DIFF_COLS)
    _write_shard(diff_dir, [_row(2.0)], DIFF_COLS)  # misma clave, payload distinto

    r = DepthL2Reconstructor(data_dir=str(tmp_path), symbol="btcusdt")
    with caplog.at_level(logging.WARNING, logger="backend.recorder.depth_l2_reconstructor"):
        r.load(ts - 1_000, ts + 1_000)

    assert r.diff_count == 1  # keep-first se mantiene
    assert any(
        "payload distinto" in rec.getMessage() for rec in caplog.records
    ), "un duplicado con payload distinto debe loguearse (W14)"


def test_read_dedup_stays_silent_on_exact_duplicates(tmp_path, caplog):
    """W14 (control): un duplicado EXACTO (caso requeue) no debe loguear."""
    import logging

    base = os.path.join(str(tmp_path), "btcusdt", "depth_l2_raw")
    diff_dir = os.path.join(base, "diff")
    ts = _BASE_MS + 1_000
    row = {
        "timestamp": ts, "U": 10, "u": 10, "pu": 9,
        "bid_prices": [100.0], "bid_qtys": [1.0],
        "ask_prices": [], "ask_qtys": [],
    }
    _write_shard(diff_dir, [row], DIFF_COLS)
    _write_shard(diff_dir, [dict(row)], DIFF_COLS)

    r = DepthL2Reconstructor(data_dir=str(tmp_path), symbol="btcusdt")
    with caplog.at_level(logging.WARNING, logger="backend.recorder.depth_l2_reconstructor"):
        r.load(ts - 1_000, ts + 1_000)

    assert r.diff_count == 1
    assert not any("payload distinto" in rec.getMessage() for rec in caplog.records)

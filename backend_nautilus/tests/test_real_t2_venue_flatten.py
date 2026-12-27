"""Behavior tests for S5 — venue flatten tool (T2).

All venue interaction goes through a fake transport implementing the same
protocol as `BinanceVenueApi`. No network, no real orders, no credential file.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest

import backend_nautilus.live.venue_flatten as vf

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _isolate_default_project_root(monkeypatch, tmp_path):
    """Never let a test load the real project's configuration file."""
    monkeypatch.setattr(vf, "_DEFAULT_PROJECT_ROOT", str(tmp_path / "default_project_root"), raising=False)


# ── Fake transport ────────────────────────────────────────────────────────────

def _order_dict(
    order_id="101", client_id="order1", side="SELL", type="LIMIT",
    qty="0.010", executed="0", reduce_only=False, close_position=False,
    trigger=None, status="NEW",
):
    return {
        "order_id": str(order_id),
        "client_order_id": client_id,
        "side": side,
        "type": type,
        "quantity": qty,
        "executed_quantity": executed,
        "reduce_only": reduce_only,
        "close_position": close_position,
        "trigger_price": trigger,
        "status": status,
    }


def _algo_dict(
    algo_id="201", client_id="algo1", side="SELL", type="STOP_MARKET",
    qty="0.010", reduce_only=True, close_position=False,
    trigger="96000.0", status="NEW",
):
    return {
        "algo_id": str(algo_id),
        "client_algo_id": client_id,
        "side": side,
        "type": type,
        "quantity": qty,
        "reduce_only": reduce_only,
        "close_position": close_position,
        "trigger_price": trigger,
        "status": status,
    }


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(float(seconds), 0.0)


class FakeVenueApi:
    """Deterministic in-memory venue (one-way mode by default)."""

    def __init__(
        self,
        *,
        hedge_mode: bool = False,
        position=None,  # dict(side="LONG"/"SHORT", quantity="0.010", entry_price="95000.0")
        orders=(),
        algos=(),
        fill_fraction: Decimal | None = None,
    ) -> None:
        self.hedge = hedge_mode
        self.position = dict(position) if position else None
        self.orders = [dict(o) for o in orders]
        self.algos = [dict(a) for a in algos]
        self.fill_fraction = fill_fraction
        self.calls = []
        self.placed = []
        self.order_history = {}
        self.next_order_id = 301
        self.script = {}
        self.sleeps = []
        self.query_statuses = {}

    # scripted failures: api.script.setdefault("positions", []).append(exc)
    def _scripted(self, name):
        plan = self.script.get(name)
        if plan:
            action = plan.pop(0)
            if isinstance(action, Exception):
                raise action
            if callable(action):
                return action(self)
        return None

    def hedge_mode(self):
        self.calls.append(("hedge_mode",))
        self._scripted("hedge_mode")
        return self.hedge

    def positions(self, symbol):
        self.calls.append(("positions", symbol))
        self._scripted("positions")
        if self.position is None:
            return []
        signed = self.position["quantity"]
        if self.position["side"] == "SHORT":
            signed = "-" + signed
        return [{
            "symbol": symbol,
            "position_side": "BOTH",
            "amount": signed,
            "entry_price": self.position.get("entry_price", "0"),
        }]

    def open_orders(self, symbol):
        self.calls.append(("open_orders", symbol))
        self._scripted("open_orders")
        return [dict(o) for o in self.orders]

    def open_algo_orders(self, symbol):
        self.calls.append(("open_algo_orders", symbol))
        self._scripted("open_algo_orders")
        return [dict(a) for a in self.algos]

    def cancel_order(self, symbol, *, order_id=None, client_order_id=None):
        self.calls.append(("cancel_order", str(order_id)))
        self._scripted("cancel_order")
        for idx, order in enumerate(self.orders):
            if str(order.get("order_id")) == str(order_id) or (
                client_order_id is not None and order.get("client_order_id") == client_order_id
            ):
                return self.orders.pop(idx)
        raise vf.VenueError("Unknown order sent.", code=-2011)

    def cancel_algo_order(self, *, algo_id=None, client_algo_id=None):
        self.calls.append(("cancel_algo", str(algo_id)))
        self._scripted("cancel_algo")
        for idx, algo in enumerate(self.algos):
            if str(algo.get("algo_id")) == str(algo_id) or (
                client_algo_id is not None and algo.get("client_algo_id") == client_algo_id
            ):
                return self.algos.pop(idx)
        raise vf.VenueError("Unknown order sent.", code=-2011)

    # ── fill helpers ──────────────────────────────────────────────────────────

    def _closing_side_for_position(self):
        if self.position is None:
            return None
        return "SELL" if self.position["side"] == "LONG" else "BUY"

    def _apply_fill(self, side, quantity, client_order_id, order_id):
        if self.position is None:
            raise vf.VenueError("ReduceOnly Order is rejected.", code=-2022)
        expected_side = self._closing_side_for_position()
        if side != expected_side:
            raise vf.VenueError("ReduceOnly Order is rejected.", code=-2022)
        held = Decimal(self.position["quantity"])
        requested = Decimal(str(quantity))
        if requested > held:
            raise vf.VenueError("ReduceOnly Order is rejected.", code=-2022)
        filled = requested if self.fill_fraction is None else requested * self.fill_fraction
        remaining = held - filled
        executed = filled
        status = "FILLED"
        if remaining > 0:
            self.position["quantity"] = format(remaining.normalize(), "f")
            status = "PARTIALLY_FILLED"
        else:
            self.position = None
        order = {
            "order_id": str(order_id),
            "client_order_id": client_order_id,
            "side": side,
            "type": "MARKET",
            "quantity": str(quantity),
            "executed_quantity": vf.format_decimal(executed),
            "reduce_only": True,
            "close_position": False,
            "trigger_price": None,
            "status": status,
        }
        self.order_history[client_order_id] = order
        self.placed.append(order)
        return order

    def place_reduce_only_market_close(self, symbol, side, quantity, client_order_id):
        self.calls.append(("place", side, str(quantity), client_order_id))
        self._scripted("place")
        order_id = self.next_order_id
        self.next_order_id += 1
        return self._apply_fill(side, quantity, client_order_id, order_id)

    def query_order(self, symbol, *, order_id=None, client_order_id=None):
        self.calls.append(("query_order", str(client_order_id or order_id)))
        self._scripted("query_order")
        order = self.order_history.get(client_order_id)
        if order is None and order_id is not None:
            for candidate in self.order_history.values():
                if str(candidate.get("order_id")) == str(order_id):
                    order = candidate
                    break
        if order is None:
            return None
        statuses = self.query_statuses.get(order.get("client_order_id"))
        if statuses:
            order = dict(order)
            order["status"] = statuses.pop(0)
        return dict(order)


def _run_flatten(api, *, symbol="BTCUSDT", timeout_s=30.0, poll_s=1.0):
    clock = FakeClock()

    def sleep(seconds):
        clock.sleep(seconds)
        sleeps = getattr(api, "sleeps", None)
        if sleeps is not None:
            sleeps.append(seconds)

    lines = []
    code = vf.flatten_position(
        api,
        symbol,
        timeout_s=timeout_s,
        poll_interval_s=poll_s,
        sleep=sleep,
        clock=clock,
        out=lines.append,
    )
    return code, "\n".join(lines)


def _run_show(api, *, symbol="BTCUSDT", lane="testnet"):
    lines = []
    code = vf.show_venue(api, symbol, lane=lane, out=lines.append, sleep=lambda s: None)
    return code, "\n".join(lines)


def _env(**overrides):
    env = {
        vf.TESTNET_KEY_ENV: "testnet-key-sentinel",
        vf.TESTNET_SECRET_ENV: "testnet-secret-sentinel",
        vf.MAINNET_KEY_ENV: "mainnet-key-sentinel",
        vf.MAINNET_SECRET_ENV: "mainnet-secret-sentinel",
    }
    env.update(overrides)
    return env


# ── Show (default, read-only) ─────────────────────────────────────────────────

def test_show_reports_position_orders_stop_coverage_and_sends_nothing():
    api = FakeVenueApi(
        position={"side": "LONG", "quantity": "0.010", "entry_price": "95000.0"},
        orders=[_order_dict(order_id="101", client_id="entry1", side="SELL", type="LIMIT")],
        algos=[_algo_dict(algo_id="201", client_id="stop1", side="SELL", type="STOP_MARKET")],
    )
    code, text = _run_show(api)
    assert code == 0
    assert "Carril: testnet" in text
    assert "Símbolo: BTCUSDT" in text
    assert "Posición: LONG 0.010 @ 95000.0" in text
    assert "Stop: cubierto 0.010 / 0.010 (OK)" in text
    assert "Órdenes normales: 1" in text
    assert "order_id=101" in text and "type=LIMIT" in text and "[entrada]" in text
    assert "Órdenes condicionales (algo): 1" in text
    assert "algo_id=201" in text and "type=STOP_MARKET" in text
    assert "trigger=96000.0" in text and "[stop]" in text
    assert not api.placed
    assert not any(c[0] in ("cancel_order", "cancel_algo", "place") for c in api.calls)


@pytest.mark.parametrize(
    "algos, expected",
    [
        ([], "Stop: FALTA 0.010 sin stop (cubierto 0.000 / 0.010)"),
        (
            [_algo_dict(algo_id="201", side="SELL", type="STOP_MARKET", qty="0.004")],
            "Stop: FALTA 0.006 sin stop (cubierto 0.004 / 0.010)",
        ),
        (
            [_algo_dict(algo_id="201", side="SELL", type="STOP_MARKET", qty="0", reduce_only=False, close_position=True)],
            "Stop: cubierto 0.010 / 0.010 (OK)",
        ),
        (
            # A take-profit is not a stop.
            [_algo_dict(algo_id="202", side="SELL", type="TAKE_PROFIT_MARKET", qty="0.010")],
            "Stop: FALTA 0.010 sin stop (cubierto 0.000 / 0.010)",
        ),
        (
            # A stop on the wrong side cannot close a long position.
            [_algo_dict(algo_id="203", side="BUY", type="STOP_MARKET", qty="0.010")],
            "Stop: FALTA 0.010 sin stop (cubierto 0.000 / 0.010)",
        ),
    ],
)
def test_show_stop_coverage(algos, expected):
    api = FakeVenueApi(
        position={"side": "LONG", "quantity": "0.010", "entry_price": "95000.0"},
        algos=algos,
    )
    code, text = _run_show(api)
    assert code == 0
    assert expected in text


def test_show_reports_flat_position():
    api = FakeVenueApi(orders=[_order_dict(order_id="101", client_id="entry1")])
    code, text = _run_show(api)
    assert code == 0
    assert "Posición: PLANA" in text
    assert "Stop: no aplica (sin posición)" in text
    assert "Órdenes normales: 1" in text


def test_show_refuses_hedge_mode():
    api = FakeVenueApi(
        hedge_mode=True,
        position={"side": "LONG", "quantity": "0.010"},
    )
    code, text = _run_show(api)
    assert code == 2
    assert "Hedge mode" in text and "one-way" in text
    assert not any(c[0] in ("cancel_order", "cancel_algo", "place") for c in api.calls)


def test_read_only_error_exit_code_when_venue_unreadable():
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    api.script["positions"] = [vf.VenueError("boom", http_status=500)] * 5
    code, text = _run_show(api)
    assert code == 1
    assert "ERROR" in text


# ── Credentials ───────────────────────────────────────────────────────────────

def test_credentials_have_no_fallback_between_lanes():
    with pytest.raises(vf.CredentialsError) as exc:
        vf.load_credentials("testnet", {vf.MAINNET_KEY_ENV: "k", vf.MAINNET_SECRET_ENV: "s"})
    assert vf.TESTNET_KEY_ENV in str(exc.value)
    assert vf.TESTNET_SECRET_ENV in str(exc.value)
    assert "k" not in str(exc.value).replace("key-sentinel", "")

    with pytest.raises(vf.CredentialsError) as exc:
        vf.load_credentials("mainnet", {vf.TESTNET_KEY_ENV: "k", vf.TESTNET_SECRET_ENV: "s"})
    assert vf.MAINNET_KEY_ENV in str(exc.value)
    assert vf.MAINNET_SECRET_ENV in str(exc.value)

    assert vf.load_credentials("testnet", _env()) == (
        "testnet-key-sentinel", "testnet-secret-sentinel",
    )
    assert vf.load_credentials("mainnet", _env()) == (
        "mainnet-key-sentinel", "mainnet-secret-sentinel",
    )


def test_cli_missing_credentials_exit_2_without_building_api(capsys):
    built = []

    def factory(lane, key, secret):
        built.append(lane)
        raise AssertionError("api must not be built without credentials")

    code = vf.main(
        ["--logs-dir", "/nonexistent"],
        api_factory=factory,
        environ={vf.MAINNET_KEY_ENV: "mainnet-key-sentinel", vf.MAINNET_SECRET_ENV: "s"},
    )
    assert code == 2
    assert built == []
    out = capsys.readouterr()
    assert vf.TESTNET_KEY_ENV in out.out + out.err
    assert "mainnet-key-sentinel" not in out.out + out.err


def test_cli_default_show_is_read_only_testnet_and_prints_no_secret(capsys, tmp_path):
    api = FakeVenueApi(position={"side": "SHORT", "quantity": "0.010", "entry_price": "95000.0"})
    built = []

    def factory(lane, key, secret):
        built.append((lane, key, secret))
        return api

    code = vf.main(
        ["--logs-dir", str(tmp_path)],
        api_factory=factory,
        environ=_env(),
    )
    assert code == 0
    out = capsys.readouterr()
    assert built == [("testnet", "testnet-key-sentinel", "testnet-secret-sentinel")]
    assert "Carril: testnet" in out.out
    assert "Posición: SHORT 0.010 @ 95000.0" in out.out
    assert "testnet-key-sentinel" not in out.out + out.err
    assert "testnet-secret-sentinel" not in out.out + out.err
    assert "mainnet-key-sentinel" not in out.out + out.err
    assert not api.placed


# ── Confirmation / mainnet ────────────────────────────────────────────────────

def test_flatten_requires_typed_or_supplied_confirmation(capsys, tmp_path):
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})

    def factory(lane, key, secret):
        return api

    code = vf.main(
        ["--logs-dir", str(tmp_path), "--flatten"],
        api_factory=factory,
        input_fn=lambda prompt: "wrong",
        environ=_env(),
    )
    assert code == 2
    assert not api.placed
    assert "confirmación" in capsys.readouterr().out.lower()

    code = vf.main(
        ["--logs-dir", str(tmp_path), "--flatten"],
        api_factory=factory,
        input_fn=lambda prompt: "FLATTEN-BTCUSDT",
        environ=_env(),
    )
    assert code == 0
    assert len(api.placed) == 1
    assert api.placed[0]["reduce_only"] is True
    capsys.readouterr()


def test_flatten_with_confirm_flag_for_scripts(capsys, tmp_path):
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    code = vf.main(
        ["--logs-dir", str(tmp_path), "--flatten", "--confirm", "FLATTEN-BTCUSDT"],
        api_factory=lambda lane, key, secret: api,
        environ=_env(),
    )
    assert code == 0
    assert len(api.placed) == 1
    assert api.position is None
    capsys.readouterr()


def test_mainnet_requires_its_own_confirmation_text(capsys, tmp_path):
    built = []

    def factory(lane, key, secret):
        built.append((lane, key, secret))
        return FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})

    code = vf.main(
        ["--logs-dir", str(tmp_path), "--mainnet", "--flatten", "--confirm", "FLATTEN-BTCUSDT"],
        api_factory=factory,
        environ=_env(),
    )
    assert code == 2
    assert built == []
    out = capsys.readouterr()
    assert "FLATTEN-MAINNET-BTCUSDT" in out.out + out.err
    assert "mainnet-key-sentinel" not in out.out + out.err

    code = vf.main(
        [
            "--logs-dir", str(tmp_path), "--mainnet", "--flatten",
            "--confirm", "FLATTEN-MAINNET-BTCUSDT",
        ],
        api_factory=factory,
        environ=_env(),
    )
    assert code == 0
    assert built == [("mainnet", "mainnet-key-sentinel", "mainnet-secret-sentinel")]
    assert "Carril: mainnet" in capsys.readouterr().out


def test_mainnet_flatten_does_not_depend_on_arming_gates(tmp_path):
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    env = _env(
        MAINNET_EXEC_ENABLED="false",
        MAINNET_EXEC_DRY_RUN="true",
        MAINNET_CONFIRM_TOKEN="",
        MAINNET_EVIDENCE_PATH="/nonexistent/evidence.json",
    )
    lines = []
    assert env["MAINNET_EXEC_ENABLED"] == "false"
    code = vf.flatten_position(
        api, "BTCUSDT", timeout_s=30.0, poll_interval_s=1.0,
        sleep=lambda s: None, clock=lambda: 0.0, out=lines.append,
    )
    assert code == 0 and api.position is None

    source = Path(vf.__file__).read_text(encoding="utf-8")
    for forbidden in ("MAINNET_EXEC_ENABLED", "MAINNET_EXEC_DRY_RUN", "assert_mainnet_safe", "execution_gate"):
        assert forbidden not in source


# ── Flatten order and safety ──────────────────────────────────────────────────

def test_flatten_cancels_entries_first_keeps_stops_until_filled_then_cancels_rest():
    api = FakeVenueApi(
        position={"side": "LONG", "quantity": "0.010", "entry_price": "95000.0"},
        orders=[_order_dict(order_id="101", client_id="entry1", side="SELL", type="LIMIT")],
        algos=[_algo_dict(algo_id="201", client_id="stop1", side="SELL", type="STOP_MARKET")],
    )
    code, text = _run_flatten(api)
    assert code == 0
    assert api.position is None
    assert api.orders == [] and api.algos == []
    kinds = [c[0] for c in api.calls]
    cancel_entry_idx = api.calls.index(("cancel_order", "101"))
    place_idx = next(i for i, c in enumerate(api.calls) if c[0] == "place")
    cancel_stop_idx = api.calls.index(("cancel_algo", "201"))
    assert cancel_entry_idx < place_idx < cancel_stop_idx
    assert len(api.placed) == 1
    assert api.placed[0]["reduce_only"] is True
    assert api.placed[0]["side"] == "SELL"
    assert api.placed[0]["quantity"] == "0.010"
    assert "Resultado: PLANO" in text


def test_flatten_partial_fill_closes_exact_remainder():
    api = FakeVenueApi(
        position={"side": "LONG", "quantity": "0.010"},
        fill_fraction=Decimal("0.6"),
    )
    # First fill leaves 0.004; second fill also uses fill_fraction -> set to None after first.
    original_apply = api._apply_fill

    def apply(side, quantity, client_order_id, order_id):
        order = original_apply(side, quantity, client_order_id, order_id)
        if order["status"] == "PARTIALLY_FILLED":
            order["status"] = "EXPIRED"
            api.order_history[client_order_id] = dict(order)
        api.fill_fraction = None
        return order

    api._apply_fill = apply
    code, text = _run_flatten(api)
    assert code == 0
    assert api.position is None
    assert [o["quantity"] for o in api.placed] == ["0.010", "0.004"]
    assert all(o["reduce_only"] is True for o in api.placed)
    assert "Resultado: PLANO" in text


def test_flatten_partial_fill_polls_until_terminal_then_closes_remainder():
    api = FakeVenueApi(
        position={"side": "LONG", "quantity": "0.010"},
        fill_fraction=Decimal("0.6"),
    )
    # order status is PARTIALLY_FILLED; query returns EXPIRED; then next close fills.
    original_apply = api._apply_fill

    def apply(side, quantity, client_order_id, order_id):
        order = original_apply(side, quantity, client_order_id, order_id)
        if order["status"] == "PARTIALLY_FILLED":
            api.query_statuses[client_order_id] = ["EXPIRED"]
        api.fill_fraction = None
        return order

    api._apply_fill = apply
    code, _ = _run_flatten(api)
    assert code == 0
    assert api.position is None
    assert [o["quantity"] for o in api.placed] == ["0.010", "0.004"]
    assert any(c[0] == "query_order" for c in api.calls)


def test_flatten_position_changed_meanwhile_rejected_2022_recloses_exact_new_qty():
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    original_place = api.place_reduce_only_market_close
    state = {"first": True}

    def place(symbol, side, quantity, client_order_id):
        if state["first"]:
            state["first"] = False
            # Position changed at the venue between read and submit.
            api.position["quantity"] = "0.004"
            api.calls.append(("place", side, str(quantity), client_order_id))
            raise vf.VenueError("ReduceOnly Order is rejected.", code=-2022)
        return original_place(symbol, side, quantity, client_order_id)

    api.place_reduce_only_market_close = place
    code, text = _run_flatten(api)
    assert code == 0
    assert api.position is None
    place_calls = [c for c in api.calls if c[0] == "place"]
    assert place_calls[0][2] == "0.010"
    assert place_calls[1][2] == "0.004"
    assert len(api.placed) == 1
    assert api.placed[0]["quantity"] == "0.004"
    assert "-2022" in text


def test_flatten_repeated_2022_exits_nonzero_with_remainder_and_keeps_stop():
    api = FakeVenueApi(
        position={"side": "LONG", "quantity": "0.010", "entry_price": "95000.0"},
        algos=[_algo_dict(algo_id="201", client_id="stop1", side="SELL", type="STOP_MARKET")],
    )
    api.script["place"] = [
        vf.VenueError("ReduceOnly Order is rejected.", code=-2022),
        vf.VenueError("ReduceOnly Order is rejected.", code=-2022),
        vf.VenueError("ReduceOnly Order is rejected.", code=-2022),
        vf.VenueError("ReduceOnly Order is rejected.", code=-2022),
    ]
    code, text = _run_flatten(api)
    assert code == 1
    assert "no quedó plano" in text
    assert "Posición restante: LONG 0.010 @ 95000.0" in text
    assert "Órdenes algo restantes: 1 (ids=201)" in text
    assert api.algos and api.algos[0]["algo_id"] == "201"  # stop kept while position open
    assert not api.placed


def test_flatten_order_already_gone_2011_on_cancel_is_benign():
    api = FakeVenueApi(
        position={"side": "LONG", "quantity": "0.010"},
        orders=[_order_dict(order_id="101", client_id="entry1", side="SELL", type="LIMIT")],
        algos=[_algo_dict(algo_id="201", client_id="stop1", side="SELL", type="STOP_MARKET")],
    )
    api.script["cancel_order"] = [vf.VenueError("Unknown order sent.", code=-2011)]
    code, text = _run_flatten(api)
    assert code == 0
    assert api.position is None
    assert api.algos == []  # stop canceled after the position is flat
    assert "ya no existía" in text


def test_flatten_rate_limit_retries_read_cancel_and_close():
    api = FakeVenueApi(
        position={"side": "LONG", "quantity": "0.010"},
        orders=[_order_dict(order_id="101", client_id="entry1", side="SELL", type="LIMIT")],
    )
    rate = vf.VenueError("Too many requests.", code=-1003, http_status=429, rate_limited=True)
    api.script["positions"] = [rate]
    api.script["cancel_order"] = [rate]
    api.script["place"] = [rate]
    code, text = _run_flatten(api)
    assert code == 0
    assert api.position is None
    assert len(api.sleeps) >= 3
    assert "Resultado: PLANO" in text


def test_flatten_lost_response_queries_before_repeating():
    class LostResponseApi(FakeVenueApi):
        def __init__(self):
            super().__init__(position={"side": "LONG", "quantity": "0.010"})
            self.lost_once = False

        def place_reduce_only_market_close(self, symbol, side, quantity, client_order_id):
            self.calls.append(("place", side, str(quantity), client_order_id))
            if not self.lost_once:
                self.lost_once = True
                order_id = self.next_order_id
                self.next_order_id += 1
                # The venue accepted and filled the order, but the response was lost.
                self._apply_fill(side, quantity, client_order_id, order_id)
                raise vf.VenueError("timeout", ambiguous=True)
            raise AssertionError("must not repeat after querying the order")

    api = LostResponseApi()
    code, text = _run_flatten(api)
    assert code == 0
    assert api.position is None
    place_calls = [c for c in api.calls if c[0] == "place"]
    query_calls = [c for c in api.calls if c[0] == "query_order"]
    assert len(place_calls) == 1
    assert len(query_calls) == 1
    assert query_calls[0][1] == place_calls[0][3]
    assert "resultado desconocido" in text.lower()


def test_flatten_lost_response_missing_order_queries_then_repeats():
    class LostBeforeSendApi(FakeVenueApi):
        def __init__(self):
            super().__init__(position={"side": "LONG", "quantity": "0.010"})
            self.failed_once = False

        def place_reduce_only_market_close(self, symbol, side, quantity, client_order_id):
            self.calls.append(("place", side, str(quantity), client_order_id))
            if not self.failed_once:
                self.failed_once = True
                raise vf.VenueError("timeout", ambiguous=True)
            order_id = self.next_order_id
            self.next_order_id += 1
            return self._apply_fill(side, quantity, client_order_id, order_id)

    api = LostBeforeSendApi()
    code, text = _run_flatten(api)
    assert code == 0
    assert api.position is None
    place_calls = [c for c in api.calls if c[0] == "place"]
    query_idx = next(i for i, c in enumerate(api.calls) if c[0] == "query_order")
    second_place_idx = [i for i, c in enumerate(api.calls) if c[0] == "place"][1]
    assert query_idx < second_place_idx
    assert len(place_calls) == 2
    assert "resultado desconocido" in text.lower()


def test_flatten_timeout_with_open_order_exits_nonzero_with_exact_remainder():
    api = FakeVenueApi(
        position={"side": "LONG", "quantity": "0.010", "entry_price": "95000.0"},
        algos=[_algo_dict(algo_id="201", client_id="stop1", side="SELL", type="STOP_MARKET")],
    )

    def pending_place(symbol, side, quantity, client_order_id):
        api.calls.append(("place", side, str(quantity), client_order_id))
        order = {
            "order_id": "999",
            "client_order_id": client_order_id,
            "side": side,
            "type": "MARKET",
            "quantity": str(quantity),
            "executed_quantity": "0",
            "reduce_only": True,
            "close_position": False,
            "trigger_price": None,
            "status": "NEW",
        }
        api.order_history[client_order_id] = order
        return order

    api.place_reduce_only_market_close = pending_place
    api.query_statuses = {}
    code, text = _run_flatten(api, timeout_s=3.0, poll_s=1.0)
    assert code == 1
    assert "no quedó plano" in text
    assert "Posición restante: LONG 0.010 @ 95000.0" in text
    assert "Órdenes algo restantes: 1 (ids=201)" in text
    assert api.algos  # stops kept while the position is open


def test_flatten_flat_with_orphan_orders_cancels_all_and_verifies():
    api = FakeVenueApi(
        orders=[_order_dict(order_id="101", client_id="entry1")],
        algos=[_algo_dict(algo_id="201", client_id="stop1")],
    )
    code, text = _run_flatten(api)
    assert code == 0
    assert api.orders == [] and api.algos == []
    assert "Resultado: PLANO" in text


def test_flatten_orphan_order_cancel_failure_exits_nonzero_with_remaining():
    api = FakeVenueApi(orders=[_order_dict(order_id="101", client_id="entry1")])
    # All cancel attempts fail with a non-benign error.
    api.script["cancel_order"] = [vf.VenueError("boom", http_status=500)] * 10
    code, text = _run_flatten(api, timeout_s=5.0, poll_s=1.0)
    assert code == 1
    assert "no quedó plano" in text
    assert "Órdenes normales restantes: 1 (ids=101)" in text


def test_flatten_is_a_noop_when_already_flat_and_no_orders():
    api = FakeVenueApi()
    code, text = _run_flatten(api)
    assert code == 0
    assert not api.placed
    assert "Resultado: PLANO" in text


def test_flatten_refuses_hedge_mode_without_sending_orders():
    api = FakeVenueApi(
        hedge_mode=True,
        position={"side": "LONG", "quantity": "0.010"},
        algos=[_algo_dict(algo_id="201")],
    )
    code, text = _run_flatten(api)
    assert code == 2
    assert "Hedge mode" in text and "one-way" in text
    assert not api.placed
    assert not any(c[0] in ("cancel_order", "cancel_algo", "place") for c in api.calls)


def test_flatten_works_for_position_opened_by_hand_without_any_snapshot(capsys, tmp_path):
    empty_logs = tmp_path / "logs"
    empty_logs.mkdir()
    api = FakeVenueApi(position={"side": "SHORT", "quantity": "0.020", "entry_price": "94000.0"})
    code = vf.main(
        [
            "--logs-dir", str(empty_logs), "--flatten",
            "--confirm", "FLATTEN-BTCUSDT",
        ],
        api_factory=lambda lane, key, secret: api,
        environ=_env(),
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "Posición: SHORT 0.020 @ 94000.0" in out
    assert "Stop: FALTA 0.020 sin stop" in out
    assert api.position is None
    assert len(api.placed) == 1
    assert api.placed[0]["side"] == "BUY"
    assert api.placed[0]["reduce_only"] is True


def test_every_order_sent_is_reduce_only_by_construction():
    source = Path(vf.__file__).read_text(encoding="utf-8")
    assert source.count("new_order(") == 1
    assert 'reduce_only="true"' in source
    # The only order-sending method exposed on the adapter is the reduce-only close.
    assert "place_reduce_only_market_close" in source


def test_binance_adapter_close_hardcodes_reduce_only():
    from types import SimpleNamespace

    class Inner:
        def __init__(self):
            self.kwargs = None

        async def new_order(self, **kwargs):
            self.kwargs = kwargs
            return SimpleNamespace(
                orderId=777,
                clientOrderId=kwargs["new_client_order_id"],
                status="FILLED",
                executedQty=kwargs["quantity"],
                origQty=kwargs["quantity"],
                avgPrice="95000.0",
            )

    inner = Inner()
    adapter = vf.BinanceVenueApi(inner)
    try:
        order = adapter.place_reduce_only_market_close("BTCUSDT", "SELL", "0.010", "rtbflat-x-1")
    finally:
        adapter.close()
    assert inner.kwargs["reduce_only"] == "true"
    assert str(inner.kwargs["order_type"].value) == "MARKET"
    assert str(inner.kwargs["side"].value) == "SELL"
    assert inner.kwargs["quantity"] == "0.010"
    assert inner.kwargs["new_client_order_id"] == "rtbflat-x-1"
    assert "position_side" not in inner.kwargs
    assert order["reduce_only"] is True
    assert order["order_id"] == "777"
    # No other order-sending method exists on the adapter.
    order_methods = [
        name for name in dir(adapter)
        if not name.startswith("_") and "order" in name and not name.startswith(("cancel", "query", "open_", "place_"))
    ]
    assert order_methods == []



# ── Live process heartbeat warning ────────────────────────────────────────────

def _write_live_snapshot(logs_root: Path, session_id: str, *, mode="testnet", age_s=0.0):
    snap_dir = logs_root / "sessions" / session_id
    snap_dir.mkdir(parents=True, exist_ok=True)
    hb_ms = int((time.time() - age_s) * 1000)
    (snap_dir / "snapshot.json").write_text(
        json.dumps({
            "status": "running",
            "mode": mode,
            "strategy": "momentum_long",
            "heartbeat_ts": hb_ms,
            "position": None,
        }),
        encoding="utf-8",
    )


def test_live_process_recent_heartbeat_warns_and_requires_extra_flag(capsys, tmp_path):
    logs = tmp_path / "logs"
    _write_live_snapshot(logs, "live_one")
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    built = []

    def factory(lane, key, secret):
        built.append(lane)
        return api

    # Read-only: warns but does not require the extra flag.
    code = vf.main(["--logs-dir", str(logs)], api_factory=factory, environ=_env())
    out = capsys.readouterr().out
    assert code == 0
    assert "live_one" in out and "puede reabrir" in out
    built.clear()

    # Flatten without the extra flag: refused before touching the venue.
    code = vf.main(
        ["--logs-dir", str(logs), "--flatten", "--confirm", "FLATTEN-BTCUSDT"],
        api_factory=factory,
        environ=_env(),
    )
    out = capsys.readouterr()
    assert code == 2
    assert "live_one" in out.out + out.err
    assert "puede reabrir" in out.out + out.err
    assert "--confirm-live-process" in out.out + out.err
    assert built == []
    assert not api.placed

    # With the explicit extra flag: warns and proceeds.
    code = vf.main(
        [
            "--logs-dir", str(logs), "--flatten", "--confirm", "FLATTEN-BTCUSDT",
            "--confirm-live-process",
        ],
        api_factory=factory,
        environ=_env(),
    )
    out = capsys.readouterr()
    assert code == 0
    assert "puede reabrir" in out.out
    assert built == ["testnet"]
    assert api.position is None


def test_stale_live_session_does_not_require_extra_flag(capsys, tmp_path):
    logs = tmp_path / "logs"
    _write_live_snapshot(logs, "old_dead_session", age_s=3600.0)
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    code = vf.main(
        ["--logs-dir", str(logs), "--flatten", "--confirm", "FLATTEN-BTCUSDT"],
        api_factory=lambda lane, key, secret: api,
        environ=_env(),
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "puede reabrir" not in out
    assert api.position is None


def test_live_session_on_other_lane_does_not_block_mainnet_flatten(capsys, tmp_path):
    logs = tmp_path / "logs"
    _write_live_snapshot(logs, "testnet_live", mode="testnet")
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    code = vf.main(
        [
            "--logs-dir", str(logs), "--mainnet", "--flatten",
            "--confirm", "FLATTEN-MAINNET-BTCUSDT",
        ],
        api_factory=lambda lane, key, secret: api,
        environ=_env(),
    )
    assert code == 0
    assert api.position is None
    capsys.readouterr()


# ── Script wrapper ────────────────────────────────────────────────────────────

def test_script_help_runs_without_network_or_credentials():
    proc = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "scripts" / "flatten_venue.py"), "--help"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "--flatten" in proc.stdout
    assert "--mainnet" in proc.stdout
    assert "--confirm" in proc.stdout
    assert "--confirm-live-process" in proc.stdout


# ── Project .env configuration (same file & precedence as the launcher) ──────

def _write_dotenv(project_root: Path, content: str) -> Path:
    project_root.mkdir(parents=True, exist_ok=True)
    path = project_root / ".env"
    path.write_text(content, encoding="utf-8")
    return path


def test_cli_loads_credentials_from_project_dotenv(capsys, tmp_path):
    project_root = tmp_path / "project"
    _write_dotenv(
        project_root,
        "# comment line\n"
        f'{vf.TESTNET_KEY_ENV}="dotenv-key-sentinel"\n'
        f"{vf.TESTNET_SECRET_ENV}='dotenv-secret-sentinel'\n"
        "OTHER_SETTING=ignored\n",
    )
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    built = []

    def factory(lane, key, secret):
        built.append((lane, key, secret))
        return api

    code = vf.main(
        ["--project-root", str(project_root), "--logs-dir", str(tmp_path / "logs")],
        api_factory=factory,
        environ={},
    )
    out = capsys.readouterr()
    assert code == 0
    assert built == [("testnet", "dotenv-key-sentinel", "dotenv-secret-sentinel")]
    assert "Posición: LONG 0.010" in out.out
    assert "dotenv-key-sentinel" not in out.out + out.err
    assert "dotenv-secret-sentinel" not in out.out + out.err


def test_dotenv_process_environment_takes_precedence(capsys, tmp_path):
    project_root = tmp_path / "project"
    _write_dotenv(
        project_root,
        f"{vf.TESTNET_KEY_ENV}=dotenv-key-sentinel\n"
        f"{vf.TESTNET_SECRET_ENV}=dotenv-secret-sentinel\n",
    )
    built = []

    def factory(lane, key, secret):
        built.append((lane, key, secret))
        return FakeVenueApi()

    code = vf.main(
        ["--project-root", str(project_root), "--logs-dir", str(tmp_path / "logs")],
        api_factory=factory,
        environ={vf.TESTNET_KEY_ENV: "process-key-sentinel"},
    )
    out = capsys.readouterr()
    assert code == 0
    # Process environment wins for the key it defines; the file fills the missing secret.
    assert built == [("testnet", "process-key-sentinel", "dotenv-secret-sentinel")]
    for secret in ("process-key-sentinel", "dotenv-secret-sentinel"):
        assert secret not in out.out + out.err


def test_dotenv_does_not_override_present_empty_process_variable(capsys, tmp_path):
    """The launcher only fills keys absent from the process environment."""
    project_root = tmp_path / "project"
    _write_dotenv(
        project_root,
        f"{vf.TESTNET_KEY_ENV}=dotenv-key-sentinel\n"
        f"{vf.TESTNET_SECRET_ENV}=dotenv-secret-sentinel\n",
    )
    built = []
    code = vf.main(
        ["--project-root", str(project_root), "--logs-dir", str(tmp_path / "logs")],
        api_factory=lambda lane, key, secret: built.append((lane, key, secret)) or FakeVenueApi(),
        environ={vf.TESTNET_KEY_ENV: ""},
    )
    out = capsys.readouterr()
    assert code == 2
    assert built == []
    assert vf.TESTNET_KEY_ENV in out.out + out.err
    assert "dotenv-key-sentinel" not in out.out + out.err
    assert "dotenv-secret-sentinel" not in out.out + out.err


def test_dotenv_has_no_cross_lane_fallback(capsys, tmp_path):
    project_root = tmp_path / "project"
    _write_dotenv(
        project_root,
        f"{vf.MAINNET_KEY_ENV}=dotenv-mainnet-key-sentinel\n"
        f"{vf.MAINNET_SECRET_ENV}=dotenv-mainnet-secret-sentinel\n",
    )
    built = []
    code = vf.main(
        ["--project-root", str(project_root), "--logs-dir", str(tmp_path / "logs")],
        api_factory=lambda lane, key, secret: built.append(lane) or FakeVenueApi(),
        environ={},
    )
    out = capsys.readouterr()
    assert code == 2
    assert built == []
    assert vf.TESTNET_KEY_ENV in out.out + out.err
    assert vf.TESTNET_SECRET_ENV in out.out + out.err
    assert "dotenv-mainnet-key-sentinel" not in out.out + out.err
    assert "dotenv-mainnet-secret-sentinel" not in out.out + out.err


def test_dotenv_invalid_lane_secret_is_never_printed(capsys, tmp_path):
    project_root = tmp_path / "project"
    _write_dotenv(
        project_root,
        f"{vf.MAINNET_KEY_ENV}=dotenv-mainnet-key-sentinel\n"
        f"{vf.MAINNET_SECRET_ENV}=dotenv-mainnet-secret-sentinel\n",
    )
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    api.script["positions"] = [
        vf.VenueError("Invalid API-key, IP, or permissions for action.", code=-2015, http_status=401)
    ] * 5
    code = vf.main(
        [
            "--project-root", str(project_root), "--mainnet",
            "--logs-dir", str(tmp_path / "logs"),
        ],
        api_factory=lambda lane, key, secret: api,
        environ={},
    )
    out = capsys.readouterr()
    assert code == 1
    assert "dotenv-mainnet-key-sentinel" not in out.out + out.err
    assert "dotenv-mainnet-secret-sentinel" not in out.out + out.err


def test_works_from_any_current_directory_with_default_project_root(capsys, tmp_path, monkeypatch):
    project_root = tmp_path / "operative_project"
    _write_dotenv(
        project_root,
        f"{vf.TESTNET_KEY_ENV}=dotenv-key-sentinel\n"
        f"{vf.TESTNET_SECRET_ENV}=dotenv-secret-sentinel\n",
    )
    elsewhere = tmp_path / "other_cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr(vf, "_DEFAULT_PROJECT_ROOT", str(project_root))

    built = []
    code = vf.main(
        [],
        api_factory=lambda lane, key, secret: built.append((lane, key, secret)) or FakeVenueApi(),
        environ={},
    )
    out = capsys.readouterr()
    assert code == 0
    assert built == [("testnet", "dotenv-key-sentinel", "dotenv-secret-sentinel")]
    assert "Carril: testnet" in out.out
    assert "dotenv-key-sentinel" not in out.out + out.err
    # The default project root is anchored to the module location, not cwd.
    assert Path(vf._REPO_ROOT).resolve() == REPO_ROOT.resolve()


# ── Emergency robustness: symbol, timeout, errors, dependency, console ───────

def test_symbol_perp_suffix_is_normalized_for_venue_calls(capsys, tmp_path):
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    code = vf.main(
        ["--logs-dir", str(tmp_path / "logs"), "--symbol", "BTCUSDT-PERP"],
        api_factory=lambda lane, key, secret: api,
        environ=_env(),
    )
    out = capsys.readouterr()
    assert code == 0
    assert "Símbolo: BTCUSDT" in out.out
    symbol_calls = [c for c in api.calls if len(c) > 1 and c[0] in (
        "positions", "open_orders", "open_algo_orders",
    )]
    assert symbol_calls
    assert all(call[1] == "BTCUSDT" for call in symbol_calls)
    assert all("BTCUSDT-PERP" not in str(call) for call in api.calls)


def test_missing_nautilus_dependency_has_clear_spanish_message(capsys, tmp_path):
    def missing(lane, key, secret):
        raise ImportError("No module named 'nautilus_trader'")

    code = vf.main(
        ["--logs-dir", str(tmp_path / "logs")],
        api_factory=missing,
        environ=_env(),
    )
    out = capsys.readouterr()
    assert code == 2
    assert "nautilus_trader" in out.out + out.err
    assert ".venv-nautilus" in out.out + out.err
    assert "Traceback" not in out.out + out.err
    for secret in ("testnet-key-sentinel", "testnet-secret-sentinel"):
        assert secret not in out.out + out.err


@pytest.mark.parametrize("code_num, http_status, expected", [
    (-2015, 401, "credenciales"),
    (-2014, 400, "credenciales"),
])
def test_keys_rejected_shows_clear_spanish_message_and_never_plana(
    capsys, tmp_path, code_num, http_status, expected,
):
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    api.script["positions"] = [
        vf.VenueError("Invalid API-key, IP, or permissions for action.", code=code_num, http_status=http_status)
    ] * 5
    code = vf.main(
        ["--logs-dir", str(tmp_path / "logs")],
        api_factory=lambda lane, key, secret: api,
        environ=_env(),
    )
    out = capsys.readouterr()
    assert code == 1
    assert "ERROR: no se pudo leer el venue" in out.out
    assert expected in out.out.lower() and "permisos" in out.out.lower()
    assert str(code_num) in out.out
    assert "PLANA" not in out.out
    assert "Traceback" not in out.out + out.err
    assert "testnet-key-sentinel" not in out.out + out.err

    # Flatten path too: unreadable venue must never report PLANO.
    code = vf.main(
        [
            "--logs-dir", str(tmp_path / "logs"), "--flatten",
            "--confirm", "FLATTEN-BTCUSDT",
        ],
        api_factory=lambda lane, key, secret: api,
        environ=_env(),
    )
    out = capsys.readouterr()
    assert code == 1
    assert "PLANO" not in out.out
    assert "Resultado: PLANO" not in out.out


def test_network_down_shows_clear_spanish_message_and_never_plana(capsys, tmp_path):
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    api.script["positions"] = [vf.VenueError("timeout", ambiguous=True)] * 5
    code = vf.main(
        ["--logs-dir", str(tmp_path / "logs")],
        api_factory=lambda lane, key, secret: api,
        environ=_env(),
        sleep=lambda _seconds: None,
    )
    out = capsys.readouterr()
    assert code == 1
    assert "ERROR: no se pudo leer el venue" in out.out
    assert "sin respuesta del venue" in out.out
    assert "PLANA" not in out.out
    assert "Traceback" not in out.out + out.err

    api.script["positions"] = [vf.VenueError("timeout", ambiguous=True)] * 5
    code = vf.main(
        ["--logs-dir", str(tmp_path / "logs"), "--flatten", "--confirm", "FLATTEN-BTCUSDT"],
        api_factory=lambda lane, key, secret: api,
        environ=_env(),
        sleep=lambda _seconds: None,
    )
    out = capsys.readouterr()
    assert code == 1
    assert "PLANO" not in out.out


def test_timestamp_outside_recv_window_explained_in_spanish(capsys, tmp_path):
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    api.script["positions"] = [
        vf.VenueError(
            "Timestamp for this request is outside of the recvWindow.",
            code=-1021, http_status=400,
        )
    ] * 5
    code = vf.main(
        ["--logs-dir", str(tmp_path / "logs")],
        api_factory=lambda lane, key, secret: api,
        environ=_env(),
    )
    out = capsys.readouterr()
    assert code == 1
    assert "reloj" in out.out.lower()
    assert "recvWindow" in out.out
    assert "-1021" in out.out
    assert "PLANA" not in out.out
    assert "Traceback" not in out.out + out.err


def test_flatten_auth_failure_midway_never_prints_plano(capsys, tmp_path):
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    api.script["place"] = [
        vf.VenueError("Invalid API-key, IP, or permissions for action.", code=-2015, http_status=401)
    ]
    code = vf.main(
        ["--logs-dir", str(tmp_path / "logs"), "--flatten", "--confirm", "FLATTEN-BTCUSDT"],
        api_factory=lambda lane, key, secret: api,
        environ=_env(),
    )
    out = capsys.readouterr()
    assert code == 1
    assert "credenciales" in out.out.lower()
    assert "Resultado: PLANO" not in out.out


def test_adapter_passes_recv_window_to_every_signed_call():
    from types import SimpleNamespace

    class Inner:
        def __init__(self):
            self.seen = []

        async def query_futures_hedge_mode(self, **kwargs):
            self.seen.append(("hedge", kwargs))
            return SimpleNamespace(dualSidePosition=False)

        async def query_futures_position_risk(self, **kwargs):
            self.seen.append(("positions", kwargs))
            return []

        async def query_open_orders(self, **kwargs):
            self.seen.append(("open_orders", kwargs))
            return []

        async def query_open_algo_orders(self, **kwargs):
            self.seen.append(("open_algo", kwargs))
            return []

        async def cancel_order(self, **kwargs):
            self.seen.append(("cancel_order", kwargs))

        async def cancel_algo_order(self, **kwargs):
            self.seen.append(("cancel_algo", kwargs))

        async def query_order(self, **kwargs):
            self.seen.append(("query_order", kwargs))
            return SimpleNamespace(
                orderId=1, clientOrderId="cid", status="FILLED", origQty="0.010",
                executedQty="0.010", side="SELL", type="MARKET", reduceOnly=True,
                closePosition=False, stopPrice=None,
            )

        async def new_order(self, **kwargs):
            self.seen.append(("new_order", kwargs))
            return SimpleNamespace(
                orderId=2, clientOrderId=kwargs["new_client_order_id"], status="FILLED",
                origQty=kwargs["quantity"], executedQty=kwargs["quantity"], avgPrice="95000",
            )

    inner = Inner()
    adapter = vf.BinanceVenueApi(inner)
    try:
        adapter.hedge_mode()
        adapter.positions("BTCUSDT")
        adapter.open_orders("BTCUSDT")
        adapter.open_algo_orders("BTCUSDT")
        adapter.cancel_order("BTCUSDT", order_id="1")
        adapter.cancel_algo_order(algo_id="2")
        adapter.query_order("BTCUSDT", client_order_id="cid")
        adapter.place_reduce_only_market_close("BTCUSDT", "SELL", "0.010", "rtbflat-x-1")
    finally:
        adapter.close()
    assert inner.seen
    for name, kwargs in inner.seen:
        assert kwargs.get("recv_window") == vf.BINANCE_RECV_WINDOW_MS, (name, kwargs)


def test_adapter_maps_binance_auth_and_timestamp_errors():
    from nautilus_trader.adapters.binance.http.error import BinanceClientError

    auth = vf._wrap_binance_error(
        BinanceClientError(status=401, message={"code": -2015, "msg": "Invalid API-key"}, headers={})
    )
    assert auth.code == -2015 and auth.http_status == 401
    assert "Invalid API-key" not in auth.message  # raw English message not surfaced

    ts = vf._wrap_binance_error(
        BinanceClientError(status=400, message={"code": -1021, "msg": "Timestamp outside recvWindow"}, headers={})
    )
    assert ts.code == -1021 and ts.http_status == 400


def _ascii_stdout(monkeypatch):
    import io

    raw = io.BytesIO()
    wrapper = io.TextIOWrapper(raw, encoding="ascii", errors="strict", write_through=True)
    monkeypatch.setattr(sys, "stdout", wrapper)
    return raw, wrapper


def test_ascii_console_does_not_crash_on_accented_output(monkeypatch, tmp_path):
    api = FakeVenueApi(position={"side": "LONG", "quantity": "0.010"})
    raw, wrapper = _ascii_stdout(monkeypatch)
    code = vf.main(
        ["--logs-dir", str(tmp_path / "logs")],
        api_factory=lambda lane, key, secret: api,
        environ=_env(),
    )
    wrapper.flush()
    text = raw.getvalue().decode("ascii")
    assert code == 0
    assert "Carril: testnet" in text
    assert "Traceback" not in text


def test_dotenv_parsing_comments_quotes_duplicates_and_precedence(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / ".env").write_text(
        "\n"
        "# comment\n"
        "NO_EQUALS_LINE\n"
        "  SPACED_KEY  =  spaced value  \n"
        'DOUBLE_QUOTED="dotted-value"\n'
        "SINGLE_QUOTED='single-value'\n"
        "\n"
        "DOUBLE=first\n"
        "DOUBLE=second\n"
        "PRESENT=from-file\n"
        "EMPTY_PRESENT=from-file\n",
        encoding="utf-8",
    )
    env = {"PRESENT": "from-process", "EMPTY_PRESENT": ""}
    vf.load_dotenv_into(project_root, env)
    assert env["SPACED_KEY"] == "spaced value"
    assert env["DOUBLE_QUOTED"] == "dotted-value"
    assert env["SINGLE_QUOTED"] == "single-value"
    assert env["DOUBLE"] == "first"
    assert env["PRESENT"] == "from-process"
    assert env["EMPTY_PRESENT"] == ""
    assert "NO_EQUALS_LINE" not in env


def test_module_top_level_imports_do_not_require_nautilus():
    import ast

    tree = ast.parse(Path(vf.__file__).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Import):
            assert all(not alias.name.startswith("nautilus_trader") for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("nautilus_trader")


def test_script_help_survives_ascii_console_encoding(tmp_path):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "ascii"
    proc = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "scripts" / "flatten_venue.py"), "--help"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="ascii",
        errors="replace",
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Traceback" not in proc.stderr
    assert "--flatten" in proc.stdout


# ── Real Nautilus 1.231 decoded structs through BinanceVenueApi ──────────────

def _real_position_rows(*, amount="-0.0080", entry="50263.0", symbol="BTCUSDT"):
    from nautilus_trader.adapters.binance.common.enums import BinanceFuturesPositionSide
    from nautilus_trader.adapters.binance.futures.schemas.account import BinanceFuturesPositionRisk

    return [BinanceFuturesPositionRisk(
        symbol=symbol,
        positionSide=BinanceFuturesPositionSide.BOTH,
        positionAmt=amount,
        entryPrice=entry,
        markPrice=entry,
        unRealizedProfit="0",
        liquidationPrice="0",
        isolatedMargin="0",
        updateTime=0,
    )]


def _real_order(
    *, order_id, client_id, side, type_, qty, executed="0.0000",
    reduce_only=True, close_position=False, trigger="0", status, avg_price=None,
):
    from nautilus_trader.adapters.binance.common.enums import (
        BinanceOrderSide,
        BinanceOrderStatus,
        BinanceOrderType,
    )
    from nautilus_trader.adapters.binance.common.schemas.account import BinanceOrder

    return BinanceOrder(
        symbol="BTCUSDT",
        orderId=int(order_id),
        clientOrderId=client_id,
        side=BinanceOrderSide(side) if isinstance(side, str) else side,
        type=BinanceOrderType(type_) if isinstance(type_, str) else type_,
        origQty=qty,
        executedQty=executed,
        reduceOnly=reduce_only,
        closePosition=close_position,
        stopPrice=trigger,
        status=BinanceOrderStatus(status) if isinstance(status, str) else status,
        avgPrice=avg_price,
    )


def _real_algo(
    *, algo_id, client_id, side="BUY", order_type="STOP_MARKET", qty="0.008",
    trigger="50314.5", reduce_only=True, close_position=False, status="NEW",
):
    from nautilus_trader.adapters.binance.futures.schemas.account import BinanceFuturesAlgoOrder

    return BinanceFuturesAlgoOrder(
        algoId=int(algo_id),
        clientAlgoId=client_id,
        algoType="CONDITIONAL",
        orderType=order_type,
        symbol="BTCUSDT",
        side=side,
        quantity=qty,
        algoStatus=status,
        triggerPrice=trigger,
        reduceOnly=reduce_only,
        closePosition=close_position,
    )


class RealStructInner:
    """Fake account HTTP API returning the real decoded msgspec structs/enums."""

    def __init__(self, *, position_rows=(), orders=(), algos=(), hedge=False):
        self.position_rows = list(position_rows)
        self.orders = list(orders)
        self.algos = list(algos)
        self.hedge = hedge
        self.cancel_calls = []
        self.new_order_calls = []
        self.query_order_calls = []
        self.on_positions = None
        self.on_orders = None
        self.on_algos = None
        self.on_new_order = None
        self.on_query_order = None

    async def query_futures_hedge_mode(self, recv_window=None):
        from nautilus_trader.adapters.binance.futures.schemas.account import (
            BinanceFuturesDualSidePosition,
        )
        return BinanceFuturesDualSidePosition(dualSidePosition=self.hedge)

    async def query_futures_position_risk(self, symbol=None, recv_window=None):
        if self.on_positions is not None:
            return self.on_positions(self)
        return list(self.position_rows)

    async def query_open_orders(self, symbol=None, recv_window=None):
        if self.on_orders is not None:
            return self.on_orders(self)
        return list(self.orders)

    async def query_open_algo_orders(self, symbol=None, recv_window=None):
        if self.on_algos is not None:
            return self.on_algos(self)
        return list(self.algos)

    async def cancel_order(self, **kwargs):
        self.cancel_calls.append(("order", dict(kwargs)))
        target = kwargs.get("order_id")
        self.orders = [
            o for o in self.orders if str(getattr(o, "orderId", "")) != str(target)
        ]
        return None

    async def cancel_algo_order(self, **kwargs):
        self.cancel_calls.append(("algo", dict(kwargs)))
        target = kwargs.get("algo_id")
        self.algos = [
            a for a in self.algos if str(getattr(a, "algoId", "")) != str(target)
        ]
        return None

    async def new_order(self, **kwargs):
        self.new_order_calls.append(dict(kwargs))
        if self.on_new_order is None:
            raise AssertionError("unexpected new_order")
        return self.on_new_order(self, kwargs)

    async def query_order(self, **kwargs):
        self.query_order_calls.append(dict(kwargs))
        if self.on_query_order is None:
            raise AssertionError("unexpected query_order")
        return self.on_query_order(self, kwargs)


def test_adapter_normalizes_real_decoded_structs_for_every_read_field():
    from nautilus_trader.adapters.binance.common.schemas.account import BinanceOrder

    inner = RealStructInner(
        position_rows=_real_position_rows(),
        orders=[
            _real_order(
                order_id=28750279698, client_id="O-...-38", side="BUY", type_="LIMIT",
                qty="0.0040", executed="0.0000", reduce_only=True,
                close_position=False, trigger="0", status="NEW",
            ),
            _real_order(
                order_id=28750279001, client_id="O-stop-normal", side="BUY",
                type_="STOP_MARKET", qty="0.0040", executed="0.0010",
                reduce_only=True, close_position=False, trigger="50300.0",
                status="PARTIALLY_FILLED",
            ),
        ],
        algos=[_real_algo(
            algo_id=1000000344040134, client_id="O-...-36", side="BUY",
            order_type="STOP_MARKET", qty="0.008", trigger="50314.5",
        )],
    )
    inner.on_new_order = lambda api, kwargs: BinanceOrder(
        symbol="BTCUSDT", orderId=28750287085,
        clientOrderId="PREFIX-" + kwargs["new_client_order_id"],
    )
    inner.on_query_order = lambda api, kwargs: _real_order(
        order_id=28750287085, client_id="PREFIX-rtbflat-1", side="BUY",
        type_="MARKET", qty="0.0080", executed="0.0080", reduce_only=True,
        close_position=False, trigger=None, status="FILLED", avg_price="50263.0",
    )

    adapter = vf.BinanceVenueApi(inner)
    try:
        assert adapter.hedge_mode() is False
        assert adapter.positions("BTCUSDT") == [{
            "symbol": "BTCUSDT",
            "position_side": "BOTH",
            "amount": "-0.0080",
            "entry_price": "50263.0",
        }]
        orders = adapter.open_orders("BTCUSDT")
        tpHalf = orders[0]
        assert tpHalf["order_id"] == "28750279698"
        assert tpHalf["client_order_id"] == "O-...-38"
        assert tpHalf["side"] == "BUY" and tpHalf["type"] == "LIMIT"
        assert tpHalf["quantity"] == "0.0040" and tpHalf["executed_quantity"] == "0.0000"
        assert tpHalf["reduce_only"] is True and tpHalf["close_position"] is False
        assert tpHalf["trigger_price"] == "0" and tpHalf["status"] == "NEW"
        stopNormal = orders[1]
        assert stopNormal["side"] == "BUY" and stopNormal["type"] == "STOP_MARKET"
        assert stopNormal["status"] == "PARTIALLY_FILLED"
        assert stopNormal["executed_quantity"] == "0.0010"

        algos = adapter.open_algo_orders("BTCUSDT")
        assert algos[0]["algo_id"] == "1000000344040134"
        assert algos[0]["client_algo_id"] == "O-...-36"
        assert algos[0]["side"] == "BUY" and algos[0]["type"] == "STOP_MARKET"
        assert algos[0]["quantity"] == "0.008" and algos[0]["status"] == "NEW"
        assert algos[0]["trigger_price"] == "50314.5"
        assert algos[0]["reduce_only"] is True and algos[0]["close_position"] is False

        placed = adapter.place_reduce_only_market_close(
            "BTCUSDT", "BUY", "0.0080", "rtbflat-1",
        )
        assert placed["order_id"] == "28750287085"
        assert placed["client_order_id"] == "PREFIX-rtbflat-1"
        assert placed["status"] == ""  # minimal ACK: no status
        assert placed["quantity"] == "0.0080"
        assert placed["executed_quantity"] == "0"
        assert placed["reduce_only"] is True

        queried = adapter.query_order("BTCUSDT", order_id="28750287085")
        assert queried["order_id"] == "28750287085"
        assert queried["client_order_id"] == "PREFIX-rtbflat-1"
        assert queried["status"] == "FILLED"
        assert queried["side"] == "BUY" and queried["type"] == "MARKET"
        assert queried["quantity"] == "0.0080"
        assert queried["executed_quantity"] == "0.0080"
        assert queried["reduce_only"] is True
    finally:
        adapter.close()


def test_show_with_real_decoded_structs_prints_clean_values():
    inner = RealStructInner(
        position_rows=_real_position_rows(),
        orders=[
            _real_order(
                order_id=28750279698, client_id="O-...-38", side="BUY",
                type_="LIMIT", qty="0.0040", executed="0.0000",
                reduce_only=True, close_position=False, trigger="0", status="NEW",
            ),
            _real_order(
                order_id=28750279001, client_id="O-stop-normal", side="BUY",
                type_="STOP_MARKET", qty="0.0040", executed="0.0000",
                reduce_only=True, close_position=False, trigger="50300.0",
                status="NEW",
            ),
        ],
        algos=[_real_algo(
            algo_id=1000000344040134, client_id="O-...-36", side="BUY",
            order_type="STOP_MARKET", qty="0.008", trigger="50314.5",
        )],
    )
    adapter = vf.BinanceVenueApi(inner)
    try:
        code, text = _run_show(adapter)
    finally:
        adapter.close()
    assert code == 0
    assert "Posición: SHORT 0.0080 @ 50263.0" in text
    assert "Stop: cubierto 0.0080 / 0.0080 (OK)" in text
    assert "side=BUY type=LIMIT" in text
    assert "side=BUY type=STOP_MARKET" in text
    assert "qty=0.0040" in text and "reduce_only=true" in text
    assert "trigger=50314.5" in text
    assert text.count("[stop]") == 2
    for forbidden in (
        "BinanceOrderSide", "BinanceOrderType", "BinanceOrderStatus",
        "BinanceFutures", "BinanceOrder", ".BUY", ".LIMIT",
    ):
        assert forbidden not in text
    assert not inner.new_order_calls and not inner.cancel_calls


@pytest.mark.parametrize("ack_status", [None, "NEW"])
def test_flatten_real_structs_filled_close_finishes_fast(ack_status):
    from nautilus_trader.adapters.binance.common.enums import BinanceOrderStatus
    from nautilus_trader.adapters.binance.common.schemas.account import BinanceOrder

    inner = RealStructInner(
        position_rows=_real_position_rows(),
        algos=[_real_algo(
            algo_id=1000000344040134, client_id="O-...-36", side="BUY",
            order_type="STOP_MARKET", qty="0.008", trigger="50314.5",
        )],
    )
    prefixed = {}

    def on_new_order(api, kwargs):
        api.position_rows = []  # the venue filled the close
        prefixed["id"] = "PX-" + kwargs["new_client_order_id"]
        return BinanceOrder(
            symbol="BTCUSDT",
            orderId=28750287085,
            clientOrderId=prefixed["id"],
            status=BinanceOrderStatus(ack_status) if ack_status else None,
            executedQty="0" if ack_status else None,
            origQty=kwargs["quantity"],
        )

    def on_query_order(api, kwargs):
        return _real_order(
            order_id=28750287085, client_id=prefixed["id"], side="BUY",
            type_="MARKET", qty="0.0080", executed="0.0080", reduce_only=True,
            close_position=False, trigger=None, status="FILLED", avg_price="50263.0",
        )

    inner.on_new_order = on_new_order
    inner.on_query_order = on_query_order
    adapter = vf.BinanceVenueApi(inner)
    clock = FakeClock()
    lines = []
    try:
        code = vf.flatten_position(
            adapter, "BTCUSDT", timeout_s=30.0, poll_interval_s=1.0,
            sleep=clock.sleep, clock=clock, out=lines.append,
        )
    finally:
        adapter.close()
    text = "\n".join(lines)
    assert code == 0
    assert "Enviada orden reduce-only MARKET BUY qty=0.0080" in text
    assert "Resultado: PLANO" in text
    assert "Resultado desconocido" not in text
    assert "tiempo agotado" not in text
    assert clock.now <= 2.0
    assert inner.query_order_calls
    # Query by venue order id (robust to a changed/prefixed client id).
    assert inner.query_order_calls[0].get("order_id") == 28750287085
    assert inner.query_order_calls[0].get("orig_client_order_id") is None
    assert inner.new_order_calls[0]["reduce_only"] == "true"
    assert inner.new_order_calls[0]["quantity"] == "0.0080"
    assert "BinanceOrder" not in text


def test_flatten_real_structs_result_response_filled_needs_no_query():
    inner = RealStructInner(position_rows=_real_position_rows())

    def on_new_order(api, kwargs):
        api.position_rows = []
        return _real_order(
            order_id=28750287085, client_id=kwargs["new_client_order_id"],
            side="BUY", type_="MARKET", qty="0.0080", executed="0.0080",
            reduce_only=True, close_position=False, trigger=None,
            status="FILLED", avg_price="50263.0",
        )

    inner.on_new_order = on_new_order
    adapter = vf.BinanceVenueApi(inner)
    clock = FakeClock()
    lines = []
    try:
        code = vf.flatten_position(
            adapter, "BTCUSDT", timeout_s=30.0, poll_interval_s=1.0,
            sleep=clock.sleep, clock=clock, out=lines.append,
        )
    finally:
        adapter.close()
    text = "\n".join(lines)
    assert code == 0
    assert "Resultado: PLANO" in text
    assert "Resultado desconocido" not in text
    assert inner.query_order_calls == []
    assert clock.now <= 2.0


@pytest.mark.parametrize("flat_reads_before_reopen", [0, 2])
def test_flatten_filled_close_then_bot_opens_new_position(flat_reads_before_reopen):
    from nautilus_trader.adapters.binance.common.enums import BinanceOrderStatus
    from nautilus_trader.adapters.binance.common.schemas.account import BinanceOrder

    old_pos = _real_position_rows(amount="-0.0080", entry="50263.0")
    new_pos = _real_position_rows(amount="-0.0080", entry="50244.475")
    old_normal = _real_order(
        order_id=28750279698, client_id="O-old-1", side="BUY", type_="LIMIT",
        qty="0.0040", executed="0.0000", reduce_only=True,
        close_position=False, trigger="0", status="NEW",
    )
    old_algo = _real_algo(
        algo_id=1000000344040134, client_id="O-old-2", side="BUY",
        order_type="STOP_MARKET", qty="0.008", trigger="50314.5",
    )
    new_normal_1 = _real_order(
        order_id=28750287251, client_id="O-new-1", side="BUY", type_="LIMIT",
        qty="0.0040", executed="0.0000", reduce_only=True,
        close_position=False, trigger="0", status="NEW",
    )
    new_normal_2 = _real_order(
        order_id=28750287277, client_id="O-new-2", side="BUY", type_="LIMIT",
        qty="0.0040", executed="0.0000", reduce_only=True,
        close_position=False, trigger="0", status="NEW",
    )
    new_algo = _real_algo(
        algo_id=1000000344047438, client_id="O-new-3", side="BUY",
        order_type="STOP_MARKET", qty="0.008", trigger="50245.0",
    )

    inner = RealStructInner(position_rows=old_pos, orders=[old_normal], algos=[old_algo])
    phase = {"filled": False, "reads": 0, "reopened": False}

    def on_positions(api):
        if not phase["filled"]:
            return list(old_pos)
        if phase["reopened"]:
            return list(new_pos)
        if phase["reads"] >= flat_reads_before_reopen:
            phase["reopened"] = True
            return list(new_pos)
        phase["reads"] += 1
        return []

    def on_orders(api):
        if phase["reopened"]:
            return list([new_normal_1, new_normal_2])
        return list(api.orders)

    def on_algos(api):
        if phase["reopened"]:
            return list([new_algo])
        return list(api.algos)

    def on_new_order(api, kwargs):
        phase["filled"] = True
        return BinanceOrder(
            symbol="BTCUSDT", orderId=28750287085,
            clientOrderId=kwargs["new_client_order_id"],
            status=BinanceOrderStatus.NEW, executedQty="0",
            origQty=kwargs["quantity"],
        )

    def on_query_order(api, kwargs):
        return _real_order(
            order_id=28750287085, client_id="rtbflat-queried", side="BUY",
            type_="MARKET", qty="0.0080", executed="0.0080", reduce_only=True,
            close_position=False, trigger=None, status="FILLED", avg_price="50263.0",
        )

    inner.on_positions = on_positions
    inner.on_orders = on_orders
    inner.on_algos = on_algos
    inner.on_new_order = on_new_order
    inner.on_query_order = on_query_order

    adapter = vf.BinanceVenueApi(inner)
    clock = FakeClock()
    lines = []
    try:
        code = vf.flatten_position(
            adapter, "BTCUSDT", timeout_s=30.0, poll_interval_s=1.0,
            sleep=clock.sleep, clock=clock, out=lines.append,
        )
    finally:
        adapter.close()
    text = "\n".join(lines)

    assert code == 3
    assert code != 1
    assert "la posición se cerró; el bot vivo abrió otra" in text
    assert "Posición nueva: SHORT 0.0080 @ 50244.475" in text
    assert "Stop: cubierto 0.0080 / 0.0080 (OK)" in text
    assert "Detenga el bot" in text
    assert "Resultado: PLANO" not in text
    assert "no quedó plano" not in text
    assert "Resultado desconocido" not in text
    assert "tiempo agotado" not in text
    assert clock.now <= 2.0
    assert len(inner.new_order_calls) == 1  # never closes the new position
    canceled = str(inner.cancel_calls)
    for new_id in ("28750287251", "28750287277", "1000000344047438"):
        assert new_id not in canceled
    if flat_reads_before_reopen == 0:
        assert inner.cancel_calls == []
    else:
        assert inner.cancel_calls
        assert "1000000344040134" in canceled

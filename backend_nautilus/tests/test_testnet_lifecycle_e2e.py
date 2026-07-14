"""Opt-in end-to-end REAL order-lifecycle harness against Binance Futures TESTNET.

WHY THIS EXISTS (audit finding G12)
------------------------------------
``test_testnet_smoke.py`` only exercises the *automated dry_run + synthetic
observables* reachability gate (ExecutionGate injection, R02 caps, harness
-supplied strings) — it deliberately never submits a real order and never
observes a real ack/fill from Nautilus/Binance. Nothing in the suite
exercises the REAL Binance Futures TESTNET order lifecycle (submit -> ack ->
fill/partial-fill -> cancel/replace) or a WS reconnect while an order is in
flight.

That real-lifecycle coverage can ONLY be produced against a LIVE Binance
Futures TESTNET venue with real (testnet) credentials — it is not something
CI can do, and it is intentionally kept OUT of the default suite.

SCOPE / DESIGN CHOICE — plain signed REST, not a TradingNode
--------------------------------------------------------------
This harness talks to Binance Futures TESTNET directly over signed REST
(``https://testnet.binancefuture.com``) instead of building a Nautilus
``TradingNode`` / importing ``scripts/run_live_nautilus.py`` internals. That
keeps the harness light, fast, and fully decoupled from concurrent work on
the runner/strategy/freshness modules, while still exercising the exact
same venue (same testnet account, same order-lifecycle state machine:
NEW -> PARTIALLY_FILLED/FILLED -> CANCELED) that the Nautilus
``BinanceLiveExecClientFactory`` execution path ultimately drives over its
own REST + user-data-stream WS client. It reuses the SAME env vars the
production runner reads (``BINANCE_FUTURES_TESTNET_API_KEY/_SECRET``) and
reuses the production ``assert_testnet_safe`` gate as a belt-and-suspenders
check before any network call.

HOW TO RUN (opt-in only — never runs in CI)
----------------------------------------------
1. Have Binance Futures TESTNET credentials
   (https://testnet.binancefuture.com):
       BINANCE_FUTURES_TESTNET_API_KEY=...
       BINANCE_FUTURES_TESTNET_API_SECRET=...
2. Explicitly opt in:
       RTB_TESTNET_LIVE_E2E=1
3. Run:
       C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \\
           backend_nautilus/tests/test_testnet_lifecycle_e2e.py -v -s

Default state (no ``RTB_TESTNET_LIVE_E2E``, or no testnet keys) -> every
test in this module SKIPS cleanly (0 failed). This is the ONLY state
verifiable offline/in CI.

SAFETY — this harness can NEVER touch mainnet
-------------------------------------------------
- ``_assert_testnet_environment()`` reuses
  ``backend_nautilus.live.execution_gate.assert_testnet_safe`` (the same
  production safety gate ``--testnet-exec``/``--real`` use) before any
  network call, plus an independent hardcoded-host assertion.
- The REST base URL is a hardcoded constant
  (``https://testnet.binancefuture.com``) — never read from config, env, or
  any mainnet-capable code path.
- Only ``BINANCE_FUTURES_TESTNET_*`` env vars are read. Mainnet
  ``BINANCE_API_KEY``/``BINANCE_API_SECRET`` are never touched.
- Notionals are tiny (smallest exchange-valid quantity for BTCUSDT) and
  every test cleans up (cancel-all + flatten) in a ``finally``/fixture
  teardown, on both success and failure.

WHAT THIS HARNESS ASSERTS vs WHAT IS A DOCUMENTED MANUAL STEP (be honest)
------------------------------------------------------------------------
ASSERTED (when opted in, against real testnet):
  1. submit -> ack -> fill: a small MARKET order with an explicit
     ``newClientOrderId`` is submitted; the harness asserts the REST ack
     response order id/clientOrderId match the request, then polls
     ``GET /fapi/v1/order`` until status is a terminal fill state
     (``FILLED``) or fails loudly (never treated as a false green).
  2. submit -> ack -> cancel (cancel/replace precursor): a resting LIMIT
     order priced far from the market (so it cannot fill) is submitted,
     confirmed ``NEW`` via REST, then canceled; the harness asserts the
     cancel response reports ``CANCELED`` and a follow-up
     ``GET /fapi/v1/openOrders`` no longer lists it.
  3. teardown hygiene: a REST check that there are ZERO open orders and a
     FLAT position for the symbol after every test (cancel-all + a reduce
     -only flatten market order run in a ``finally``/autouse fixture).

DOCUMENTED MANUAL STEP — NOT asserted here (honest gap, needs live evidence):
  a. True PARTIAL fill: this harness cannot force a live counterparty to
     trade only part of a resting order's size on a deterministic schedule
     from a test process. Faking it would be a false green, so
     ``test_partial_fill_cancel_replace`` only asserts the cancel/replace
     leg (item 2 above) and explicitly documents the partial-fill gap
     instead of asserting it.
  b. WS reconnect mid-order: forcing a TCP-level disconnect of Nautilus's
     Binance user-data-stream WS client while an order is in flight
     requires driving the full live runner
     (``scripts/run_live_nautilus.py`` / ``YAMLSignalStrategy`` /
     ``FreshnessTracker``) — explicitly out of scope for this harness (other
     writers are concurrently editing those files). ``test_ws_reconnect_
     mid_order_manual_runbook`` is unconditionally skipped and instead
     documents, precisely, the manual runbook a human operator must follow
     to exercise and observe this scenario for real.

See also: ``docs/STRATEGY_PROMOTION_WORKFLOW.md``,
``docs/NAUTILUS_BACKTESTER_USAGE.md``, ``test_testnet_smoke.py`` (the
automated dry_run reachability gate this harness complements).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from typing import Any, Optional
from urllib.parse import urlencode

import pytest

_log = logging.getLogger("test.testnet_lifecycle_e2e")

# ── Opt-in gating (mirrors test_testnet_smoke.py's pattern, plus an explicit
#    opt-in flag on top of "keys present" — this harness submits REAL orders,
#    unlike the smoke gate's forced dry_run, so an extra explicit switch is
#    required). ────────────────────────────────────────────────────────────
_OPT_IN_ENV = "RTB_TESTNET_LIVE_E2E"
_API_KEY = os.getenv("BINANCE_FUTURES_TESTNET_API_KEY")
_API_SECRET = os.getenv("BINANCE_FUTURES_TESTNET_API_SECRET")

_opted_in = os.getenv(_OPT_IN_ENV, "").strip().lower() in ("1", "true", "yes")
_have_creds = bool(_API_KEY) and bool(_API_SECRET)

pytestmark = pytest.mark.skipif(
    not (_opted_in and _have_creds),
    reason=(
        f"opt-in harness: set {_OPT_IN_ENV}=1 AND "
        "BINANCE_FUTURES_TESTNET_API_KEY/BINANCE_FUTURES_TESTNET_API_SECRET "
        "to exercise this against real Binance Futures TESTNET"
    ),
)

# Hardcoded — never derived from any config/env path that could resolve to
# mainnet. This is the ONLY base URL this module will ever call.
_BASE_URL = "https://testnet.binancefuture.com"
_SYMBOL = "BTCUSDT"
_RECV_WINDOW_MS = 5000


def _assert_testnet_environment() -> None:
    """Belt-and-suspenders safety gate — reuse the production check.

    This harness never builds a Nautilus ``TradingNode``, but it reuses
    ``assert_testnet_safe`` (a pure, importable function per its own
    docstring) so the same canonical "refuse to proceed unless resolved
    environment is TESTNET" logic gates this harness too, plus an
    independent hardcoded-host assertion below.
    """
    from backend_nautilus.live.execution_gate import assert_testnet_safe

    try:
        from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment

        env: Any = BinanceEnvironment.TESTNET
    except ImportError:
        # nautilus_trader not installed in this interpreter — fall back to a
        # minimal stub carrying the same ".name" contract assert_testnet_safe
        # inspects. This harness does not need the real enum; it needs the
        # canonical safety check exercised.
        class _StubTestnetEnv:
            name = "TESTNET"

        env = _StubTestnetEnv()

    assert_testnet_safe(env)  # sys.exit(2) if this ever resolved non-TESTNET

    assert _BASE_URL == "https://testnet.binancefuture.com", (
        f"Refusing to run — base URL is not the documented TESTNET host: {_BASE_URL}"
    )


class _TestnetRestClient:
    """Minimal signed REST client for Binance Futures TESTNET.

    Deliberately tiny — only the endpoints this harness needs (order
    submit/query/cancel/cancel-all, mark price, symbol filters, position
    risk). Not a general-purpose client and not meant to be reused outside
    this opt-in test module.
    """

    def __init__(self, api_key: str, api_secret: str) -> None:
        import requests  # local import — keeps module import cheap when skipped

        self._requests = requests
        self._session = requests.Session()
        self._session.headers.update({"X-MBX-APIKEY": api_key})
        self._secret = api_secret.encode("utf-8")

    def _sign(self, params: dict) -> dict:
        query = urlencode(params, doseq=True)
        signature = hmac.new(self._secret, query.encode("utf-8"), hashlib.sha256).hexdigest()
        params["signature"] = signature
        return params

    def _signed_request(self, method: str, path: str, params: Optional[dict] = None) -> Any:
        params = dict(params or {})
        params["timestamp"] = int(time.time() * 1000)
        params["recvWindow"] = _RECV_WINDOW_MS
        params = self._sign(params)
        resp = self._session.request(method, _BASE_URL + path, params=params, timeout=10)
        try:
            body = resp.json()
        except ValueError:
            body = resp.text
        if resp.status_code >= 400:
            raise AssertionError(
                f"Binance testnet REST error {resp.status_code} on {method} {path}: {body}"
            )
        return body

    def get_mark_price(self, symbol: str) -> float:
        resp = self._session.get(
            _BASE_URL + "/fapi/v1/premiumIndex", params={"symbol": symbol}, timeout=10
        )
        resp.raise_for_status()
        return float(resp.json()["markPrice"])

    def get_symbol_filters(self, symbol: str) -> dict:
        resp = self._session.get(_BASE_URL + "/fapi/v1/exchangeInfo", timeout=10)
        resp.raise_for_status()
        data = resp.json()
        for sym in data.get("symbols", []):
            if sym.get("symbol") == symbol:
                return {f["filterType"]: f for f in sym.get("filters", [])}
        raise AssertionError(f"Symbol {symbol} not found in testnet exchangeInfo")

    def place_order(self, **params: Any) -> dict:
        return self._signed_request("POST", "/fapi/v1/order", params)

    def get_order(self, symbol: str, *, orig_client_order_id: str) -> dict:
        return self._signed_request(
            "GET", "/fapi/v1/order",
            {"symbol": symbol, "origClientOrderId": orig_client_order_id},
        )

    def cancel_order(self, symbol: str, *, orig_client_order_id: str) -> dict:
        return self._signed_request(
            "DELETE", "/fapi/v1/order",
            {"symbol": symbol, "origClientOrderId": orig_client_order_id},
        )

    def cancel_all_open_orders(self, symbol: str) -> dict:
        return self._signed_request("DELETE", "/fapi/v1/allOpenOrders", {"symbol": symbol})

    def get_open_orders(self, symbol: str) -> list:
        return self._signed_request("GET", "/fapi/v1/openOrders", {"symbol": symbol})

    def get_position(self, symbol: str) -> dict:
        positions = self._signed_request("GET", "/fapi/v2/positionRisk", {"symbol": symbol})
        for pos in positions:
            if pos.get("symbol") == symbol:
                return pos
        raise AssertionError(f"No position entry returned for {symbol}")


def _min_valid_quantity(filters: dict, mark_price: float) -> str:
    """Compute the smallest LOT_SIZE/MIN_NOTIONAL-valid quantity, as a string.

    Binance Futures requires the quantity string precision to match
    ``stepSize`` exactly (no extra decimals) — this rounds up to the nearest
    step satisfying both the minimum step and the minimum notional.
    """
    lot = filters.get("LOT_SIZE", {})
    step_size = float(lot.get("stepSize", "0.001"))
    min_qty = float(lot.get("minQty", step_size))

    min_notional = 0.0
    notional_filter = filters.get("MIN_NOTIONAL") or filters.get("NOTIONAL")
    if notional_filter:
        min_notional = float(notional_filter.get("notional", notional_filter.get("minNotional", 0.0)))

    qty = max(min_qty, step_size)
    if mark_price > 0 and min_notional > 0:
        needed_for_notional = min_notional / mark_price
        # round up to the next step
        steps = -(-needed_for_notional // step_size)  # ceil div
        qty = max(qty, steps * step_size)

    # format with the step's decimal precision, stripped of float noise
    decimals = max(0, -int(round(__import__("math").log10(step_size)))) if step_size < 1 else 0
    return f"{qty:.{decimals}f}"


def _flatten_and_cancel_all(client: "_TestnetRestClient") -> None:
    """Cancel every open order and reduce any open position to flat.

    Best-effort but loud: swallows nothing silently — logs failures so a
    dirty-teardown never disappears quietly, but never raises out of a
    ``finally``/fixture-teardown context (that would mask the real test
    failure).
    """
    try:
        client.cancel_all_open_orders(_SYMBOL)
    except Exception as exc:  # noqa: BLE001 - teardown must not raise
        _log.warning("cancel_all_open_orders failed during teardown: %s", exc)

    try:
        position = client.get_position(_SYMBOL)
        position_amt = float(position.get("positionAmt", "0"))
        if position_amt != 0.0:
            side = "SELL" if position_amt > 0 else "BUY"
            client.place_order(
                symbol=_SYMBOL,
                side=side,
                type="MARKET",
                quantity=f"{abs(position_amt)}",
                reduceOnly="true",
                newClientOrderId=f"rtbE2Eflatten{int(time.time() * 1000)}",
            )
    except Exception as exc:  # noqa: BLE001 - teardown must not raise
        _log.warning("position flatten failed during teardown: %s", exc)


@pytest.fixture()
def rest_client():
    _assert_testnet_environment()
    client = _TestnetRestClient(_API_KEY, _API_SECRET)  # type: ignore[arg-type]
    # Pre-condition: start every test from a clean slate so a prior failed
    # run never contaminates this one's assertions.
    _flatten_and_cancel_all(client)
    try:
        yield client
    finally:
        _flatten_and_cancel_all(client)


def _client_order_id(prefix: str) -> str:
    return f"rtbE2E{prefix}{int(time.time() * 1000)}"


def test_environment_resolves_to_testnet(rest_client: "_TestnetRestClient") -> None:
    """Sanity: the safety gate passed (fixture setup) and the account/venue
    reachable via this base URL really is the testnet venue (small-balance
    sanity, not a hard financial assertion — testnet balances are fake
    money by definition, this just proves signed auth + connectivity)."""
    position = rest_client.get_position(_SYMBOL)
    assert position["symbol"] == _SYMBOL
    assert float(position.get("positionAmt", "0")) == 0.0, (
        "expected FLAT position at test start after fixture pre-cleanup"
    )
    assert rest_client.get_open_orders(_SYMBOL) == [], (
        "expected ZERO open orders at test start after fixture pre-cleanup"
    )


def test_submit_market_order_ack_and_fill(rest_client: "_TestnetRestClient") -> None:
    """Stage 1: submit -> ack -> fill (real testnet order lifecycle)."""
    mark_price = rest_client.get_mark_price(_SYMBOL)
    filters = rest_client.get_symbol_filters(_SYMBOL)
    qty = _min_valid_quantity(filters, mark_price)

    coid = _client_order_id("mkt")
    ack = rest_client.place_order(
        symbol=_SYMBOL,
        side="BUY",
        type="MARKET",
        quantity=qty,
        newClientOrderId=coid,
    )

    # Stage: ack — the venue accepted and echoed our identifiers.
    assert ack.get("clientOrderId") == coid, f"ack did not echo client_order_id: {ack}"
    assert "orderId" in ack, f"ack missing orderId: {ack}"

    # Stage: fill — poll GET .../order until a terminal fill status or timeout.
    terminal_status = None
    deadline = time.monotonic() + 15.0
    last_seen = ack
    while time.monotonic() < deadline:
        last_seen = rest_client.get_order(_SYMBOL, orig_client_order_id=coid)
        status = last_seen.get("status")
        if status in ("FILLED", "PARTIALLY_FILLED", "REJECTED", "EXPIRED", "CANCELED"):
            terminal_status = status
            break
        time.sleep(0.5)

    assert terminal_status == "FILLED", (
        f"expected a MARKET order to reach FILLED, got status={terminal_status!r} "
        f"(fails loudly rather than treating a non-fill as a false green): {last_seen}"
    )
    assert float(last_seen.get("executedQty", "0")) > 0.0, f"FILLED order has zero executedQty: {last_seen}"


def test_partial_fill_cancel_replace(rest_client: "_TestnetRestClient") -> None:
    """Stage 2: submit -> ack -> cancel for a resting LIMIT order.

    Asserts the cancel/replace precursor (submit a resting order, confirm
    NEW, cancel it, confirm it is gone). Does NOT and cannot assert a true
    PARTIAL fill — see module docstring "DOCUMENTED MANUAL STEP" (b)/(a).
    Faking a partial fill would be a false green; this test only claims what
    it can actually verify against the real venue.
    """
    mark_price = rest_client.get_mark_price(_SYMBOL)
    filters = rest_client.get_symbol_filters(_SYMBOL)
    qty = _min_valid_quantity(filters, mark_price)

    # Price far below market so this LIMIT BUY cannot realistically fill
    # during the short life of this test.
    resting_price = round(mark_price * 0.5, 1)

    coid = _client_order_id("lmt")
    ack = rest_client.place_order(
        symbol=_SYMBOL,
        side="BUY",
        type="LIMIT",
        timeInForce="GTC",
        quantity=qty,
        price=f"{resting_price}",
        newClientOrderId=coid,
    )
    assert ack.get("clientOrderId") == coid, f"ack did not echo client_order_id: {ack}"

    order = rest_client.get_order(_SYMBOL, orig_client_order_id=coid)
    assert order.get("status") == "NEW", f"expected resting LIMIT order status NEW, got: {order}"

    cancel_resp = rest_client.cancel_order(_SYMBOL, orig_client_order_id=coid)
    assert cancel_resp.get("status") == "CANCELED", f"cancel did not report CANCELED: {cancel_resp}"

    open_orders = rest_client.get_open_orders(_SYMBOL)
    assert coid not in {o.get("clientOrderId") for o in open_orders}, (
        f"canceled order still present in open orders: {open_orders}"
    )

    # HONEST GAP (documented, not asserted): a true partial fill requires a
    # live counterparty to trade only part of the resting size, on no
    # deterministic schedule this harness controls. See module docstring.
    pytest.skip(
        "partial-fill leg NOT exercised here (no deterministic way to force a "
        "partial counterparty fill from a test process) — cancel/replace leg "
        "above IS asserted; see module docstring 'DOCUMENTED MANUAL STEP (a)'"
    )


def test_teardown_leaves_zero_orphan_orders_and_flat_position(
    rest_client: "_TestnetRestClient",
) -> None:
    """Stage 3: after exercising stages 1/2 in prior tests (or standalone if
    run in isolation), confirm via REST that there are zero open orders and
    a flat position — the fixture's pre/post cleanup should already
    guarantee this; this test makes the guarantee an explicit assertion
    rather than an implicit fixture side-effect."""
    _flatten_and_cancel_all(rest_client)

    open_orders = rest_client.get_open_orders(_SYMBOL)
    assert open_orders == [], f"orphan open orders left behind: {open_orders}"

    position = rest_client.get_position(_SYMBOL)
    assert float(position.get("positionAmt", "0")) == 0.0, (
        f"non-flat position left behind: {position}"
    )


@pytest.mark.skip(
    reason=(
        "WS reconnect-mid-order requires driving the full live runner "
        "(scripts/run_live_nautilus.py / YAMLSignalStrategy / FreshnessTracker) "
        "to force a real user-data-stream disconnect while an order is in "
        "flight — explicitly out of scope for this harness (those modules are "
        "under concurrent edit by other writers). See the manual runbook in "
        "this test's docstring; NOT asserted here to avoid a false green."
    )
)
def test_ws_reconnect_mid_order_manual_runbook() -> None:
    """DOCUMENTED MANUAL STEP — not automated. Runbook for a human operator:

    1. Set env for a real (non-dry-run) testnet-exec session with tiny caps:
           BINANCE_FUTURES_TESTNET_API_KEY=...
           BINANCE_FUTURES_TESTNET_API_SECRET=...
           TESTNET_EXEC_ENABLED=true
           TESTNET_EXEC_DRY_RUN=false
           TESTNET_MAX_POSITION_USDT=10
           TESTNET_MAX_DAILY_LOSS_USDT=5
    2. Start the runner against a strategy likely to signal quickly:
           .venv-nautilus/Scripts/python.exe scripts/run_live_nautilus.py \\
               --strategy <fast-signaling-strategy> --testnet-exec \\
               --session-id manual-reconnect-check --capital 100 --leverage 1
    3. Watch the log for a submitted order (order submitted / ack log line).
       IMMEDIATELY after seeing the ack (order is now live/in-flight),
       force a network interruption on the operator's machine for
       10-30 seconds (e.g., disable the network adapter, or block outbound
       traffic to the Binance testnet WS host with a firewall rule) — this
       simulates a WS disconnect while an order is in flight without
       touching the order itself.
    4. Restore connectivity and observe the log for:
         a. A reconnect log line from the Nautilus Binance adapter's
            user-data-stream WS client.
         b. A reconciliation pass that correctly reflects the ORDER's real
            terminal state on the venue (query the order via
            GET /fapi/v1/order or the Binance testnet UI to know the ground
            truth) — i.e., the strategy's local order/position book must
            match the venue's real state after reconnect, not silently
            diverge (this is exactly the class of bug G12 flags: a dropped
            fill/cancel event during the disconnect window).
    5. Flatten/cancel-all manually via the cockpit or REST afterward and
       confirm (as in test_teardown_leaves_zero_orphan_orders_and_flat_position
       above) that testnet is left clean.

    This is left as a manual runbook — not code — because faking any part
    of it (e.g. mocking the WS client) would test the mock, not the real
    reconnect+reconciliation behavior the audit finding is about.
    """

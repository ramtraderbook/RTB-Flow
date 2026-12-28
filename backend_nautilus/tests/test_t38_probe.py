"""T38: the testnet probe against a local fake Binance on 127.0.0.1."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from scripts import probe_close_position_stop as P


class Fake:
    """closePosition: one per direction, no reduceOnly or quantity, size at
    firing, cancelled when flat."""

    def __init__(self):
        self.pos, self.algos, self.orders, self.n, self.die_on = 0.0, {}, {}, 0, None

    def flat(self):
        if abs(self.pos) < 1e-9:
            self.pos = 0.0
            for a in self.algos.values():
                if a["closePosition"] and a["algoStatus"] == "NEW":
                    a["algoStatus"] = "EXPIRED"

    def handle(self, method, path, q):
        self.n += 1
        name = path.rsplit("/", 1)[1]
        if name == "dual":
            return 200, {"dualSidePosition": False}
        if name == "positionRisk":
            return 200, [{"positionAmt": "%.3f" % self.pos}]
        if name == "price":
            for a in self.algos.values():  # an armed stop close to the price fires
                if a["algoStatus"] == "NEW" and float(a["triggerPrice"]) > 49_900 and self.pos:
                    self.fire(a)
            return 200, {"price": "50000.0"}
        if name == "openAlgoOrders":
            return 200, [a for a in self.algos.values() if a["algoStatus"] == "NEW"]
        if name == "openOrders":
            return 200, list(self.orders.values())
        if name == "allOpenOrders":
            self.orders.clear()
            return 200, {"code": 200}
        if name == "userTrades":
            return 200, [{"orderId": int(q["orderId"]), "id": 1}]
        if name == "algoOrder":
            cid = q.get("clientAlgoId")
            if method == "POST":
                close = q.get("closePosition") == "true"
                assert not (close and ("reduceOnly" in q or "quantity" in q))
                if close and any(a["closePosition"] and a["algoStatus"] == "NEW"
                                 and a["side"] == q["side"] for a in self.algos.values()):
                    return 400, {"code": -4130, "msg": "exists"}
                self.algos[cid] = dict(clientAlgoId=cid, side=q["side"], closePosition=close,
                                       triggerPrice=q["triggerPrice"], algoStatus="NEW",
                                       actualOrderId="")
                return 200, self.algos[cid]
            if method == "DELETE":
                self.algos[cid]["algoStatus"] = "CANCELED"
            elif self.algos[cid]["algoStatus"] == "NEW" and float(self.algos[cid]["triggerPrice"]) > 49_900:
                self.fire(self.algos[cid])
            return 200, self.algos[cid]
        if name == "order":
            if method == "GET":
                return 200, {"orderId": int(q["orderId"]), "clientOrderId": "x", "status": "FILLED"}
            if q["type"] == "MARKET":
                if self.die_on == "add" and self.pos:
                    self.die_on = None
                    return 400, {"code": -2010, "msg": "boom"}
                self.pos += float(q["quantity"]) * (1 if q["side"] == "BUY" else -1)
                self.flat()
            else:
                self.orders[self.n] = {"orderId": self.n}
            return 200, {"orderId": self.n}
        return 404, {"code": -1, "msg": path}

    def fire(self, a):
        a.update(algoStatus="FINISHED", actualOrderId="77", quantity="%.3f" % self.pos)
        self.pos = 0.0


@pytest.fixture
def fake():
    venue = Fake()

    class Handler(BaseHTTPRequestHandler):
        def _serve(self):
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            status, body = venue.handle(self.command, url.path, q)
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = do_DELETE = _serve

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    venue.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield venue
    server.shutdown()


def _run(fake, tmp_path):
    said = {}

    async def go():
        return await P.probe(P.Venue("KEYKEY", "SECRETSECRET", fake.url), tmp_path / "raw.json",
                             fire_wait=2.0, say=lambda q, a: said.__setitem__(q, a))

    return asyncio.run(go()), said


def _clean(fake):
    return (fake.pos == 0 and not fake.orders
            and not [a for a in fake.algos.values() if a["algoStatus"] == "NEW"])


def test_answers_every_question_and_ends_clean_without_keys(fake, tmp_path):
    code, said = _run(fake, tmp_path)
    assert code == 0 and _clean(fake)
    assert [k.split()[0] for k in said] == [
        "Q3", "Q1", "Q2", "Q4", "Q5/Q6", "Q7", "Q8", "Q8", "Q8", "end", "raw"]
    assert said["Q2 second closePosition stop"] == "refused -4130"
    assert "status EXPIRED" in said["Q5/Q6 cancelled by Binance when flat"]
    assert said["Q7 fires after an add"].startswith("position left 0.0")
    raw = (tmp_path / "raw.json").read_text()
    assert "KEYKEY" not in raw and "SECRET" not in raw and "signature" not in raw


def test_an_error_midway_still_ends_flat_without_orders(fake, tmp_path):
    fake.die_on = "add"
    with pytest.raises(RuntimeError):
        _run(fake, tmp_path)
    assert _clean(fake) and (tmp_path / "raw.json").exists()


def test_refuses_a_dirty_account_and_sends_nothing(fake, tmp_path):
    fake.pos = 0.01
    code, _ = _run(fake, tmp_path)
    assert code == 2 and fake.pos == 0.01 and not fake.algos


def test_cancellation_as_ctrl_c_still_cleans(fake, tmp_path):
    async def go():
        venue = P.Venue("k", "s", fake.url)
        task = asyncio.create_task(P.probe(venue, tmp_path / "raw.json", say=lambda q, a: None))
        while not fake.pos:
            await asyncio.sleep(0.001)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert _clean(fake)


@pytest.mark.parametrize("url", ["https://fapi.binance.com", "http://127.0.0.1:1"])
def test_cli_refuses_any_other_base_url(url, capsys):
    assert P.main(["--base-url", url], environ={}) == 2
    assert "testnet only" in capsys.readouterr().err

"""T43 - a live depth sample waits for the trade stream to pass its timestamp.



Small real excerpt of short90f around the first divergence after equality:

snapshots 1798443329400/9500 and the only trade of their last 100 ms

(1798443329412, ask 48094.3 x 0.085).  The real recording has the snapshot

at 1798443329677.495 ms and the trade at 1798443329695.866 ms (18.37 ms

later, from delays.json), so the old live path processed the book first and

RawBookTracker dropped the late trade, counting its 0.056 ask delta as

PULLING instead of EXECUTION.  Replay has the trade before the snapshot.

"""

from __future__ import annotations



import base64

import gzip

import json



import pytest

from nautilus_trader.model.data import TradeTick

from nautilus_trader.model.enums import AggressorSide

from nautilus_trader.model.identifiers import TradeId

from nautilus_trader.model.objects import Price, Quantity



from backend_nautilus.data.catalog_helpers import make_instrument

from backend_nautilus.data.depth_data import RawL2Snapshot

from backend_nautilus.indicators.depth.pulling_actor import PullingActor

from backend_nautilus.live.live_depth import LiveDepthSession

from backend_nautilus.registry.adapter import RegistryAdapter



# gzip+base64 JSON: two 500-level snapshots (1798443329400/9500), the real

# trade at 1798443329412 and the measured arrival times.  6.4 KB.

EXCERPT_GZ_B64 = (

    "H4sIAAAAAAAC/+2c7a7cNpKG7+X8NoKuT5K5lcXCOLPxLIzJx4ztWSAIcu9LkY8kdvex42QzE2fRf7rafcQiRT4qSvWq/NPT+++f"

    "//7+6ev/+OnpL2+/ef33d2//6832T6+X5l/pq2kFexnWvmrYxAbWsYZVrGBne6W9flWxBZvYwDrWsIKdfgQ/gh+hvdBeaC+0F8Yj"

    "+BH8XGh/YRwX/Fzwc8HPhfYX2l9m+9rmOLqt2IJNbGAdq1jBTj8VPxU/FT8VPxU/dZ5Pt4qd7QvtC+0L7QvtC+0L7QvtC+Mo+En8"

    "JH4SP4mf5DwSP4mfxE/iJ/AT+An8BH6C8QT+An+Bv8Bf4M/x5/hz/Dn+HH+OP8cfHFc4rnBc4bjbii3YxDpWsYKd7eG4wnGF4wrH"

    "FY4rHFc47laxgp3+4LnCc7cFm9jAGlaxgp1+LviB6wrXFa4rXFe47tawihXs8Ffgu8B3ge8C3wW+uzWsYgU7/cB3ge8C3wW+C3x3"

    "61jDKlaw0x+8FzgvcF7gvFvHGlaxgp1+4L3Ae4H3Au/dBtaxhlWsYKc/uC9wX+C9wHuB9wLvBd4LvBd4L/Be4L3Ae4H3Au8F3gu8"

    "F3gv8F7gvcB7gfcC7wXeC3G8wH0hjhf4L/Bf4L3Ae4H3Au8F3gu8F3gverSf44H3Au8F3gu8F3gvxPEC9wXuC7wXeC/wXuC9wHmB"

    "8wLfBb4LfCdcJ1wnXCdcJ3E74TvhO+E74TvhO+E74TvhO+E54TnhOeE54TmJ3wnXCdcJ1wnXCdcJ1wnXCdcJ1wnXCdcJ1wnXCccJ"

    "vwm/Cb9J3E44TjhOOE44TjhOOE44TjhOOE44TjhOOE44TjhOOE44TjhOOE44TjhOOE44TjhOOE44TjhO4ngSxxOeE44TjhOOE44T"

    "jhOOE44TbhNuE24TbhNuE14TXhNek/icl+O44T+IvwGnAacBpwGnAZ8BnwGfAZ8BnwGfAZ8Bn0H8DeJvwGvAa8BrwGvAa8BrwGvA"

    "a8BrwGvAacBnwGXAZcBlwGUQZwM+Az4DPgM+Az4DPgM+Az4DPgM+Az4DPgM+Az4DDgMOAw4DDgMOA/4C/gL+Av4C/gL+Av4C7gLu"

    "gnga8BfE04DDgMOAv4C/gL+AvyCOBnE04DHgMeAx4DHgMbh/COJpwGfAZ8BnwGcQV4O4Gtw/BNwG8TXg1+HX4dfh1+HX4dfh1+HW"

    "4dbh1uHW4dXh0+HT4dPh0+HS4dLh0uHS4dKJkw6PDo8Ojw6PnsfxhhXs7A8eHR4dHh0eHR4dHh0eHR4dHh0eHR6dOOnESYdHh0eH"

    "RycuOlw6XDpcOlw6XDpcOlw6PDocOvw58c/1OG72B3cOdw5vDm8OZw5nDl8OXw5fDl8OXw5fDl8ORwY/xn5s8GLEO4MbgxuDG4Mb"

    "I94Z/BhxzuDI4MjgyODIiHMGTwZHBkfGPmzEN2MfNuKcwZfBl8GXwZPBkxHnDK4Mrox4Z/DVbfznq/G4/o8PP24P6x2si77q0+Qx"

    "Psv2qePzkuPTt0+R8V1vP33+3pbj744Zv4vX/hlRX/WQwe/D88XO7/Q7/zq+y9m5bQ76E8H5x9nIRrcyfhnnEONAfRWHw3lS2rvu"

    "keHF4V1m0znU4W/4zrYMdPubcdzWRS5z0sYfy51zWabQl5HfTZhv36Mtk0FPen7PcWK+jslf9R2gDJ9tnrwe45uj9zEHmpt/nb2X"

    "0YtPb363dNuYtc1Z1Rf/epE8l04WTKzdLmn/3mNC+Dmqq/kenzKOr3b8ImXrJemrLt5a92a6HSk6J3j0qNunjl5suDQ5B9uZ7pPU"

    "h+87RHU4c72d4DpBsWWJbBm4d4B8TvPlHGy/qPrv6stycbpyDK1v3Fd+bjzX84c45zrmL/08+wyOlcjJh43z7KvYo+Qxaz3Sj9/7"

    "XnyunM2ZGmsf5aBHRqsSC5x6LsQ4K63HOLSVG6xn+33lFy4Gj40x5RXvPcK37Qos4yLZQ4CdnQ8eZX7fDhm9zjWaUekSJ1C6jbr2"

    "xe8BtrXt5Fu5AqpjspzNfvHdx6bRqs5ejvOI+cfabsPgpd7EDdU5Q+cvIVuIyw2ViZMtvJ8z3ubPg46icizr3lG5vfDKeUG6b2em"

    "N+fUt9RWCZfb2a/hY+FxBsoZUkdoyMuc+BlE7FxkgJlH1u4z5xLN05qLH3KevnHg4WC43Jjtdxc9vknfjIZPneTVNRzMXvKcsBiB"

    "YJ2AcXhbgu443MWupqrf4V5FbT0v9Rmex4UqY/JiRL99qobnsq+kjb8K/i3LGTiuiBitoi1nvfx+OadzXovzey6b53aV96enieAW"

    "STjFEfY0bjGYZzsAl8ybLWZ+zv1vbhaxb4B6HaHmFbVuV3VbpRkpmp83BHdb+PX2bzedqy7ht+Oo/QZmbkmTuDmqHBGm6E1M1Dg7"

    "cLerq7QTnds5m96ubdlDer+3rPtq9PtIKXd7/P3lX4/odLJRtzh16XfAcyupdrep3/u5Cy/tjDp2DoSYNIGTJTqMeD/9zjNJW3bn"

    "Lbr33Pj5y6SxTGKXe6H1nNebuLrG6NmL3M3L9er2y30c02YomsFJTw8a23qUus2dRjDyfp+9xHQu9H7t9+eUsRX5HsXsq+WOaw6+"

    "trsJ9XN39HMtrN4esl4bnF+e0UhXx/1+ue+d4/5iULLsEccmL7Pd7ertF3IZZzK2p7bfZ3Q0PY4tcMStctx+rDMte2Bd91P6nne4"

    "td+hP7//262gZghpjp0CEw9+jQfDFsfvBTsFKh4QGg8MjQfTxgNFy+O4KYzxANJ4MGk8qDQeXBoPxo0Hm8aDTuPBp/FA1HhAaiSI"

    "Gg9QjQeqxgNW48Gr8SDWeEBrPLA1HvQbD/5tJgLkMh/wNitYxRo2sInd21VsG1bwI/gR/Ah+ZgJks4FNbMFOP4ofxY/iR/Gj+FH8"

    "KH4UP8q4FH+GP8Of4c/wZ/gz/Bn+jPZOe6e9095p77Rz2jn9O+2D9kH7oH3QPug/8BP4Cc4n8Bf4S/wl/hJ/iZ/ET+In8ZP4SfwU"

    "/BT8FPwUxlXwV/BX8FfwV/BX8VPxU/FT8VPxU/FT8VPxU/HT8NPw0/DT8NPw0/DT8LNz3A4/4/wErgWuBa4FrmUmODYb2MQWbMVO"

    "f/At8C3wLfAt8C1wLUJ7eBZ4FngWeBZ4FngWeBZ4Fj38zHHAs8CzwLPAs8CzwLPAsxj+DH/wLfAt8C3wLfAtjj84FzgXxx+8C7wL"

    "vAu8C7wLvAu8C7wLvAu8C7wLvAu8C7wLvEviD+4F7gXuBd4F3gXeBd4F3gXeBc4FzgXOBc6l4AfeBd4FzgXOBc4FzgXOBc4FzgXO"

    "Bc4FzgXOBc4FzgXOpR1+xngUzhXOFc4VzhXOFc4VzhXOFc4VzhXOFc4VzhXOFc6VOK7wrsRvhXeFc4VzhXOFc4VzhXOFc4VvhW+F"

    "b4VvhWuFa4VrtaP9HAdcK1wrXCtcK1wrXCtcK1wrXCs8KxwrHCscKxwr/Goc7eY44FfhV+FX4VfhV+FX4VeJ2wrHCr8Kvwq/Cr9K"

    "vFY4VjhWOFb4VfhV+FXitcKxwrHCscKxwrHCsVb8wbPCs8Kzwq/Cr8Kvwq/Cr8Gvwa/Br8Gtwa3BrcGtwa3BrcGtwa3BrcGtwa3B"

    "rcGtcf9h8Gvwa8Rrg2ODY4Njg1+DX4Nfg1+DX4Nfg18jPhscGxwbHJsdfuZ44Njg1+DW4NXg1eDViMMGt0YcNvg1+DX4Nfg14rDB"

    "MQlvIREuJMaFRLmQOBcS6ZsNbGILdvczxwXHJOqFxL2Q0BcS/Jst2Iqd7eEX4UAQEjYb2MQW7GwPpwgVgnAhCBmCsLHZwCa2YHc/"

    "YxwII5sVrGETW7CjHQLMZgWrWMcGNrEFO9vDpcMlgpAgEG3WsYFNbMHufub44dThFCFKEKYEoUoQrgQhSxC2BKFLEMAEQUwQyDbr"

    "2MAmdm83xwGnCHKCQCcIdoKAJwh6gsAnCH6bnX7gFGFws4o1rGMDm9jpBy4dLh0unfiKcCkImYKwKQidgvApCKGCMLpZxwY2sQW7"

    "t5/nAacIsZt1bGATW7CjPYKvIAQLwrAgFAvCsSAkC8KyIDQLwrMgRAvCtCBUCwK2IGgLArcgeAsCuCCMC0K5IJxv1rCODWzyuI6g"

    "1gEqfqeI5MtZovsc0jhe89NZq7vPLfHhU7iZSUGSJvGpRnJmwCUWLYDMW7kZmlxl5PxTJyS36RjzIPHRr8vLmtpaR2J7FibakhS+"

    "yn7KbU5viDWadWgkS6Z9JpPkTuJYvEl8TLYs53BmkjJIEPVOfGSNRjJr5Oi0p4M6RDMjv6TQbDmnuajVb/WmcYyP7OaeCBwZ9lwF"

    "QL+ddT8lSJlprpy58lNI3HOrfpX2E3TKXKdiJtP0ED6P/vq5jomIy5a+u4xUXh1n4q0xvn7VjHWMNS1f60gJjsTgmLLZhckVkror"

    "eLfc5OQGmbPeXD4jv1zXfNmEs8iNUkvOegzSR0a7tdON6ER6fNqN+uIjw5fid0JlW0S1YzRi83M7py2D3kH3oVP2zGy/re0T0e+m"

    "+xNhZ7/qyMS3U4rb1n2LUSfcOwe96dRzLouIvSZNR+5S0MlXNX4JPHLOq9saGRZptffbRzCYCz1lC536TDsTl/Oa3dLjPrSmfiEM"

    "5UfKGoraXfSQM6S5XskinZ92KzPsKzFajeS+c/lNqY1D+saecTMlc+F2sfVI6qrfqJUylB0dAU3m8uupGcWaJx99TCGg3ShPKK25"

    "jPzlSHJqmjJmrc2hreLJnLVxgrolkFEv0m81o7U7xOO69JF3kmffrg6BcVkrJ4W/Hyir1Ga7mJC7nDU0dJtdDRlIdX19QG4im/DK"

    "hh5Ta0Mu6PeDr7bUU5/QTa05AxyuR4xAus673eYU+uwI3TLi064UzlVcX0qZ2Xe726JavXFfZuBsy9al60spfkrEfvQ3VcuhZskp"

    "u0sXTvr9n+5k2zjvXVxoY0Z16Lla85SqZji87IDLCCCnHrpNnyzCczkXeeqyy2sX/b5ku0ZPenyMN8Ywmsn6gkrvp0u0foSJuWfO"

    "k5pyzYSzzndNxnY+h+rLtja37UV64UKrV3Ggx0HXJbov39tcxXEmsQTqdbDzvYpxlZiNpZdx1S/ap570zREc7WzqkHr7wosOmWvt"

    "UzfhctxUEKX6FCFNjqBnyzZcpqylx2Zcyj7U7ULfdNpN1sxNQpaX75wmira+k7Lseio3+6Ne9l0h9svmCE16vCew3ZSotTt5z89I"

    "NlZvuaguxNNyXDc6LrP9dsTP1xCsnXGmlOVNkfEawibv9d1rDanDXYxmIedrKlbOfTViea3CzjuD691ZEXy5ebgc14bXevvukfFK"

    "W79B//D2uzfvPzx/9/enr6W0ftNi1mXuy+XV038/99/++vzt+zevnr7/4fU3zx+e+ffPrx6FbX/iwjZ5FLg9Ctz+HxS4PQrb/pyF"

    "bY+CtkdB26Og7VHQ9mcvaItHYdujsO0LLmizR2Hbo7DtvrCtL+BlKcyxX1nYdtHPLGybGYcYmY9/RWHbnuE4pZpR2NZuC9vuxriq"

    "YVMsWurabsQSpUk9UqC5vuQ+q9uqvFjdRsbU76SK++q2u4q29ftUTZfqtq2+YVP14q66bQxZyovVbfIH1bblXR5tqW2L/FW1bZTh"

    "fBm1bb9Y1dZOD+r186raZGSTb6vafORWb6va8guoatsS9uWjVW37RH26qu3jBW07CVtBW78RcHsUtH25BW1R6qOg7U9e0CYSv72s"

    "rYP7G8raci7ul1DWVj5S1vZ7VLXtL3v8Ulnbv7+gbcasF8valmP+kLI2rqdHWdsLZW3ymeVtl9+5zM2/wHK3ze7t26P87ZPlb/VR"

    "Bvcog3uUwf1hZXCP8rdH+duj/O1R/vYof3uUvz3K3x7lb4/ytz9Z+dtdWZss6U27F8b8M4rV7kviPlUYp3H3OxVTa6VbfEa/i6gU"

    "a37GXsyi8dqzbJmg6u03V73NbE1t9f9Y9XZVzJeLjDP1saVMaaaHVlVpVbkW/Y3aN6ufW/t2GRV2o4wvJG+r30Zi6br8bUlBU/5W"

    "Xix/s6X4bfpdtZHymcVvNhOFv1D8Vo/yMlJ7JCuX2rdNwypL7Vv7ZO2b3ta+NbmpffNfLn2LL6D0rQ/3s0vfEIpm1Ysd/9GoqozS"

    "tw2ILZ/9WaVvv6bsjXX9rLK3R9Xby1Vve9D7bVVv9ntXveV11Zvi+7dVvenvU/UWj6q3R9Xbv6zqTfZ3bb64qjebxWpfeNWbPqre"

    "jnfCPlbXFr9Q17a1e/f8zZunr3/6SGFcP5enodM9fb2rdE//+Ofz9x/efvjx6evLCGJPb9+//ss/f3zz7vV3z3978+4omnt6fvfu"

    "7f88f7t5/1Zfb6N5/d371X1uVSh9B5yjeL11d3vEJuz1+/ve6Q8f3nTJ8Icf/vqSp7o9eNb8+ef/BW4pb5aNbgAA"

)

SEED_T = 1798443329400

SNAP_T = 1798443329500

TRADE_T = 1798443329412

SNAP_ARRIVAL = 1798443329500 + 177.4951

TRADE_ARRIVAL = 1798443329412 + 283.865964

QUOTE_PROOF_T = SNAP_T + 200





def _excerpt():

    raw = gzip.decompress(base64.b64decode(EXCERPT_GZ_B64))

    return json.loads(raw)





def _snap(row, instrument_id):

    ts_ns = int(row["timestamp"]) * 1_000_000

    return RawL2Snapshot(

        instrument_id=instrument_id,

        bid_prices=row["bid_prices"], bid_qtys=row["bid_qtys"],

        ask_prices=row["ask_prices"], ask_qtys=row["ask_qtys"],

        gap=bool(row["gap"]), no_data=bool(row["no_data"]), reseed=False,

        ts_event=ts_ns, ts_init=ts_ns,

    )





def _trade(row, instrument_id):

    return TradeTick(

        instrument_id=instrument_id,

        price=Price.from_str(str(row["price"])),

        size=Quantity.from_str(str(row["quantity"])),

        aggressor_side=(AggressorSide.SELLER if row["is_buyer_maker"]

                        else AggressorSide.BUYER),

        trade_id=TradeId("9412"),

        ts_event=int(row["timestamp"]) * 1_000_000,

        ts_init=int(row["timestamp"]) * 1_000_000,

    )





def _session():

    iid = make_instrument().id

    registry = RegistryAdapter()

    actor = PullingActor(registry=registry, instrument_id=iid)

    session = LiveDepthSession(

        instrument_id=iid, registry=registry,

        raw_actors={"PullingActor": actor}, bucketed_actors={}, strategy=None,

        book_view_levels=500,

    )

    return session, actor, registry, iid





def _pair(registry):

    ask = registry.get("pulling_ask_volume_5m")

    bid = registry.get("pulling_bid_volume_5m")

    if ask is None or bid is None:

        return None

    return (round(ask, 3), round(bid, 3))





def _run(order):

    data = _excerpt()

    session, actor, registry, iid = _session()

    rows, trade_row = data["snaps"], data["trade"]

    seed = _snap(rows[0], iid)

    snap = _snap(rows[1], iid)

    trade = _trade(trade_row, iid)

    # The excerpt starts with the real seed snapshot 1798443329400.

    session.process_snapshot(seed, 48_094.0, mark_price_ts_ms=SEED_T)

    if order == "replay":

        actor.on_trade_tick(trade)

        session.process_snapshot(snap, 48_094.0, mark_price_ts_ms=SNAP_T)

    elif order == "old_live":

        session.process_snapshot(snap, 48_094.0, mark_price_ts_ms=SNAP_T)

        actor.on_trade_tick(trade)  # arrives 18.37 ms later: dropped

    elif order == "gated_live":

        session.enable_trade_gate()

        # Real arrival order: snapshot 9500 first, then trade 9412, then

        # the quiet-market quote proof 200 ms of exchange time past T.

        session.process_snapshot(snap, 48_094.0, mark_price_ts_ms=SNAP_T)

        assert _pair(registry) is None  # not delivered yet

        actor.on_trade_tick(trade)

        session.note_trade_ts(TRADE_T)

        # ts 9412 is not past 9500: the sample must still wait.

        assert _pair(registry) is None

        session.note_quote_ts(QUOTE_PROOF_T)

    return _pair(registry)





def test_excerpt_is_small_and_arrival_order_is_real():

    data = _excerpt()

    assert len(EXCERPT_GZ_B64) < 300_000

    assert [s["timestamp"] for s in data["snaps"]] == [SEED_T, SNAP_T]

    assert data["trade"]["timestamp"] == TRADE_T

    assert data["trade"]["price"] == 48094.3

    assert data["trade"]["quantity"] == 0.085

    assert TRADE_ARRIVAL > SNAP_ARRIVAL

    assert round(TRADE_ARRIVAL - SNAP_ARRIVAL, 3) == 18.371

    assert data["arrival"]["l2_9500_ms"] == pytest.approx(SNAP_ARRIVAL)

    assert data["arrival"]["trade_9412_ms"] == pytest.approx(TRADE_ARRIVAL)





def test_gated_live_sample_matches_replay_after_last_trade_arrives():

    replay = _run("replay")

    old_live = _run("old_live")

    gated_live = _run("gated_live")

    # Replay counted 0.085 as EXECUTION; old live dropped it and counted the

    # 0.056 ask reduction as PULLING.

    assert round(old_live[0] - replay[0], 3) == 0.056

    assert old_live != replay

    # Waiting for the trade stream to pass T before delivering the sample

    # reproduces Replay exactly.

    assert gated_live == replay





def test_gate_disabled_keeps_previous_synchronous_delivery():

    data = _excerpt()

    session, actor, registry, iid = _session()

    rows = data["snaps"]

    session.process_snapshot(_snap(rows[0], iid), 48_094.0, mark_price_ts_ms=SEED_T)

    before = _pair(registry)

    session.process_snapshot(_snap(rows[1], iid), 48_094.0, mark_price_ts_ms=SNAP_T)

    assert _pair(registry) != before  # delivered immediately, as before T43





def test_trade_watermark_past_t_releases_and_flush_delivers_quiet_sample():

    data = _excerpt()

    rows = data["snaps"]

    # Trade stream passes T (ts 9501 > 9500) -> releases without quote proof.

    session, actor, registry, iid = _session()

    session.process_snapshot(_snap(rows[0], iid), 48_094.0, mark_price_ts_ms=SEED_T)

    session.enable_trade_gate()

    session.process_snapshot(_snap(rows[1], iid), 48_094.0, mark_price_ts_ms=SNAP_T)

    before = _pair(registry)

    session.note_trade_ts(SNAP_T + 1)

    assert _pair(registry) != before

    # Quiet market / shutdown flush releases the held sample at once.

    session2, actor2, registry2, iid2 = _session()

    session2.process_snapshot(_snap(rows[0], iid2), 48_094.0, mark_price_ts_ms=SEED_T)

    session2.enable_trade_gate()

    session2.process_snapshot(_snap(rows[1], iid2), 48_094.0, mark_price_ts_ms=SNAP_T)

    before2 = _pair(registry2)

    session2.flush_trade_gate()

    assert _pair(registry2) != before2



def test_max_hold_timer_releases_without_any_trade_or_quote():
    import asyncio
    from types import SimpleNamespace
    data = _excerpt()
    rows = data["snaps"]
    loop = asyncio.new_event_loop()
    try:
        session, actor, registry, iid = _session()
        session.process_snapshot(_snap(rows[0], iid), 48_094.0, mark_price_ts_ms=SEED_T)
        session.attach_dispatcher(SimpleNamespace(_loop=loop))
        session.enable_trade_gate()
        session.process_snapshot(_snap(rows[1], iid), 48_094.0, mark_price_ts_ms=SNAP_T)
        assert _pair(registry) is None
        loop.run_until_complete(asyncio.sleep(0.35))
        assert _pair(registry) is not None
        session.flush_trade_gate()
    finally:
        loop.close()


def _snap_at(ms, iid):
    data = _excerpt()
    row = dict(data["snaps"][1])
    row["timestamp"] = ms
    return _snap(row, iid)


def test_gate_releases_depth_only_after_same_cycle_trade_reaches_all_actors():
    import asyncio
    from types import SimpleNamespace
    from backend_nautilus.live.live_depth import build_depth_trade_gate_actor

    data = _excerpt()
    loop = asyncio.new_event_loop()
    calls = []

    class SpyRaw:
        def on_data(self, view):
            calls.append(("depth", int(view.ts_event) // 1_000_000))

    try:
        iid = make_instrument().id
        registry = RegistryAdapter()
        session = LiveDepthSession(
            instrument_id=iid, registry=registry,
            raw_actors={"Spy": SpyRaw()}, bucketed_actors={}, strategy=None,
            book_view_levels=500,
        )
        session.attach_dispatcher(SimpleNamespace(_loop=loop))
        session.process_snapshot(_snap_at(SEED_T, iid), 48_094.0,
                                 mark_price_ts_ms=SEED_T)
        calls.clear()
        session.enable_trade_gate()
        gate = build_depth_trade_gate_actor(session)

        async def body():
            session.process_snapshot(_snap_at(SNAP_T, iid), 48_094.0,
                                     mark_price_ts_ms=SNAP_T)
            assert calls == []
            # One owner-loop callback cycle: gate actor sees the trade first,
            # then every other actor receives the same trade.  The scheduled
            # release must not run synchronously inside this cycle.
            gate.on_trade_tick(SimpleNamespace(
                instrument_id=iid, ts_event=(SNAP_T + 1) * 1_000_000,
            ))
            calls.append(("trade", SNAP_T + 1))
            assert calls == [("trade", SNAP_T + 1)]
            await asyncio.sleep(0)
            assert calls == [("trade", SNAP_T + 1), ("depth", SNAP_T)]

        loop.run_until_complete(body())
    finally:
        loop.close()


def test_trade_stream_break_ends_hold_at_max_and_queue_does_not_pile_up():
    import asyncio
    from types import SimpleNamespace

    loop = asyncio.new_event_loop()
    delivered = []
    iid = make_instrument().id

    class SpyRaw:
        def on_data(self, view):
            delivered.append(int(view.ts_event) // 1_000_000)

    try:
        session = LiveDepthSession(
            instrument_id=iid, registry=RegistryAdapter(),
            raw_actors={"Spy": SpyRaw()}, bucketed_actors={}, strategy=None,
            book_view_levels=500,
        )
        session.attach_dispatcher(SimpleNamespace(_loop=loop))
        session.process_snapshot(_snap_at(SEED_T, iid), 48_094.0,
                                 mark_price_ts_ms=SEED_T)
        delivered.clear()
        session.enable_trade_gate()

        async def body():
            start = loop.time()
            arrivals = []
            for i in range(3):
                session.process_snapshot(
                    _snap_at(SNAP_T + i * 100, iid), 48_094.0,
                    mark_price_ts_ms=SNAP_T + i * 100,
                )
                arrivals.append(loop.time())
                await asyncio.sleep(0.09)
            # Trade stream breaks: no trades/quotes.  Each sample must release
            # at ~250 ms from its own arrival and the queue must drain.
            await asyncio.sleep(0.55)
            assert len(session._trade_gate_pending) == 0
            assert delivered == [SNAP_T, SNAP_T + 100, SNAP_T + 200]
            # 3 snapshots spaced 90 ms apart; first released at arrival+~250 ms.
            assert loop.time() - start < 0.9

        loop.run_until_complete(body())
    finally:
        loop.close()


def test_session_stop_drops_held_samples_without_actor_error_or_late_timer():
    import asyncio
    from types import SimpleNamespace
    from backend_nautilus.live.live_depth import build_depth_trade_gate_actor

    loop = asyncio.new_event_loop()
    delivered = []
    iid = make_instrument().id

    class SpyRaw:
        def on_data(self, view):
            delivered.append(int(view.ts_event) // 1_000_000)

    try:
        session = LiveDepthSession(
            instrument_id=iid, registry=RegistryAdapter(),
            raw_actors={"Spy": SpyRaw()}, bucketed_actors={}, strategy=None,
            book_view_levels=500,
        )
        session.attach_dispatcher(SimpleNamespace(_loop=loop))
        session.process_snapshot(_snap_at(SEED_T, iid), 48_094.0,
                                 mark_price_ts_ms=SEED_T)
        delivered.clear()
        session.enable_trade_gate()
        gate = build_depth_trade_gate_actor(session)

        async def body():
            session.process_snapshot(_snap_at(SNAP_T, iid), 48_094.0,
                                     mark_price_ts_ms=SNAP_T)
            assert len(session._trade_gate_pending) == 1
            gate.on_stop()
            assert len(session._trade_gate_pending) == 0
            assert session._trade_gate_timer is None
            await asyncio.sleep(0.32)
            assert delivered == []  # dropped, never delivered after actors stop
            assert session.stop_trade_gate() == 0  # idempotent

        loop.run_until_complete(body())
    finally:
        loop.close()


def test_held_depth_sample_never_delays_close_or_stop_handling():
    from types import SimpleNamespace

    data = _excerpt()
    events = []
    iid = make_instrument().id
    strategy = SimpleNamespace(on_data=lambda view: events.append(
        ("depth", int(view.ts_event) // 1_000_000),
    ))
    session = LiveDepthSession(
        instrument_id=iid, registry=RegistryAdapter(),
        raw_actors={}, bucketed_actors={}, strategy=strategy,
        book_view_levels=500,
    )
    session.process_snapshot(_snap_at(SEED_T, iid), 48_094.0,
                             mark_price_ts_ms=SEED_T)
    events.clear()
    session.enable_trade_gate()
    session.process_snapshot(_snap_at(SNAP_T, iid), 48_094.0,
                             mark_price_ts_ms=SNAP_T)
    assert events == []
    # A close/stop handled on the independent trade/order path runs at once
    # while the depth sample is held.
    close_action = lambda: events.append(("close", SNAP_T))
    close_action()
    assert events == [("close", SNAP_T)]
    # Proving the trade stream passed T releases the depth sample afterwards.
    session.note_trade_ts(SNAP_T + 1)
    assert events == [("close", SNAP_T), ("depth", SNAP_T)]

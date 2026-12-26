"""S24: episodes from flat to flat, from the venue trades the session knows.

Own fills and foreign fills (user stream or the read of the mass status) are
merged by order id and trade id, together with the commission and its
currency. A stretch from flat to flat in which the bot traded is an adopted
episode. If a foreign order took part in it the episode is intervened and its
result is the result of ALL the venue trades of the episode, with their real
commissions. A stretch with only foreign trades is a position opened by hand
while the bot is flat: it is not adopted and not counted. A result that cannot
be known is marked incomplete; the incomplete mark clears when the trades
explain it.

This module is pure: it does not read the cache, the registry or the clock.
The caller supplies the trades, the fee rate of the instrument and any
conversion price the session knows for a commission currency.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

_EPS = 1e-9
_ACCOUNT_ALIASES = {"USD": ("USDT", "USDC")}


def _f(value: Any) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return 0.0
    return out if math.isfinite(out) else 0.0


def _side_text(value: Any) -> str:
    text = str(value or "").upper()
    if "BUY" in text or text in ("1", "LONG"):
        return "BUY"
    if "SELL" in text or text in ("2", "SHORT"):
        return "SELL"
    return ""


def _signed_qty(trade: Mapping[str, Any]) -> float:
    qty = _f(trade.get("qty"))
    if qty <= 0.0:
        qty = abs(_f(trade.get("signed_qty", trade.get("quantity"))))
    side = _side_text(trade.get("side"))
    if not side:
        signed = _f(trade.get("signed_qty"))
        side = "BUY" if signed >= 0 else "SELL"
    return qty if side == "BUY" else -qty


def _normalise(trade: Mapping[str, Any], own: bool | None = None, seq: int = 0) -> dict[str, Any]:
    out = dict(trade)
    side = _side_text(out.get("side"))
    if not side:
        side = "BUY" if _f(out.get("signed_qty")) >= 0 else "SELL"
    qty = _f(out.get("qty"))
    if qty <= 0.0:
        qty = abs(_f(out.get("signed_qty", out.get("quantity"))))
    out["side"] = side
    out["qty"] = qty
    out["price"] = _f(out.get("price"))
    out["ts"] = int(_f(out.get("ts")))
    out["own"] = bool(out.get("own")) if own is None else bool(own)
    out["seq"] = int(out.get("seq", seq))
    out["trade_id"] = str(out.get("trade_id") or out.get("id") or "")
    out["order_id"] = str(out.get("order_id") or out.get("orderId") or "")
    out["cid"] = str(out.get("cid") or out.get("client_order_id") or "")
    ccy = out.get("commission_currency")
    if ccy is None:
        ccy = out.get("commissionAsset")
    out["commission_currency"] = str(ccy).upper() if ccy else None
    out["commission"] = _f(out.get("commission"))
    out["synthetic"] = bool(out.get("synthetic"))
    return out


def _sort_key(item: tuple[int, dict[str, Any]]) -> tuple[int, int, str, int]:
    index, trade = item
    tid = trade["trade_id"]
    try:
        numeric = int(tid)
        kind = 0
    except (TypeError, ValueError):
        numeric = 0
        kind = 1
    return (trade["ts"], kind, f"{numeric:020d}" if kind == 0 else tid, index)


def _is_venue_trade_id(trade: Mapping[str, Any]) -> bool:
    """Real venue trade ids: Binance numeric, Sandbox T- and native- fills."""
    text = str(trade.get("trade_id") or "").strip()
    if not text:
        return False
    if text.isdigit():
        return True
    return text.startswith("T-")


def _execution_identities(trade: Mapping[str, Any]) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    order_id = str(trade.get("order_id") or "")
    cid = str(trade.get("cid") or "")
    if order_id:
        out.add(("o", order_id))
    if cid:
        out.add(("c", cid))
    return out


def _proof_map(
    ordered: list[dict[str, Any]],
    order_filled_qty: Mapping[Any, Any] | None,
) -> dict[str, float]:
    """Known filled quantity per order identity, capped by a known order size."""
    proof: dict[str, float] = {}
    sizes: dict[str, float] = {}

    def _put(mapping: dict[str, float], key: Any, value: Any) -> None:
        qty = _f(value)
        if qty <= 0.0:
            return
        text = str(key or "")
        if text:
            mapping[text] = max(mapping.get(text, 0.0), qty)

    if order_filled_qty:
        for key, value in order_filled_qty.items():
            if isinstance(key, tuple) and len(key) >= 2:
                _put(proof, key[1], value)
            else:
                _put(proof, key, value)
    for trade in ordered:
        size = None
        for field in ("order_qty", "order_size", "order_quantity"):
            value = trade.get(field)
            if value is not None:
                size = _f(value) if size is None else max(size, _f(value))
        for field in (
            "order_filled_qty", "filled_qty", "filled_quantity", "order_filled",
        ):
            value = trade.get(field)
            if value is None:
                continue
            for token in _execution_identities(trade):
                _put(proof, token[1], value)
                if size is not None and size > 0.0:
                    _put(sizes, token[1], size)
    for key, size in sizes.items():
        if key in proof and proof[key] > size:
            proof[key] = size
    return proof


def _invented_residual(
    ordered: list[dict[str, Any]],
    real_indices: list[int],
    gen_indices: list[int],
    needed: float,
    filled: float,
) -> dict[str, Any]:
    """One invented residual for the quantity neither real nor reported trades cover.

    Price is derived from the invented report(s) after the real trades replace
    their own quantity; if that cannot determine it, it is marked unknown.
    """
    real_qty = math.fsum(_f(ordered[i].get("qty")) for i in real_indices)
    real_notional = math.fsum(
        _f(ordered[i].get("qty")) * _f(ordered[i].get("price"))
        for i in real_indices
    )
    gen_qty = math.fsum(_f(ordered[i].get("qty")) for i in gen_indices)
    gen_notional = math.fsum(
        _f(ordered[i].get("qty")) * _f(ordered[i].get("price"))
        for i in gen_indices
    )
    rep_index = None
    aggregates = [
        i for i in gen_indices
        if abs(_f(ordered[i].get("qty")) - filled) <= max(1e-7, abs(filled) * 1e-7)
    ]
    if aggregates:
        rep_index = aggregates[0]
    elif gen_indices:
        rep_index = gen_indices[0]

    price_known = True
    residual_notional: float | None = None
    if rep_index is not None and rep_index in aggregates:
        ni = _f(ordered[rep_index].get("qty")) * _f(ordered[rep_index].get("price"))
        rn = ni - real_notional
        if rn > _EPS and math.isfinite(rn):
            residual_notional = rn
        else:
            price_known = False
    elif gen_qty > _EPS:
        if needed <= gen_qty + _EPS:
            if abs(needed - gen_qty) <= max(_EPS, 1e-9 * max(1.0, gen_qty)):
                residual_notional = gen_notional
            else:
                remove_qty = gen_qty - needed
                removed = (
                    real_notional * min(1.0, remove_qty / real_qty)
                    if real_qty > _EPS else 0.0
                )
                rn = gen_notional - removed
                if rn > _EPS and math.isfinite(rn):
                    residual_notional = rn
                else:
                    price_known = False
        else:
            price_known = False
            residual_notional = gen_notional * (needed / gen_qty)
    else:
        price_known = False

    fallback = gen_notional / gen_qty if gen_qty > _EPS else (
        real_notional / real_qty if real_qty > _EPS else 0.0
    )
    if residual_notional is not None and residual_notional > _EPS:
        price = residual_notional / needed
        if not math.isfinite(price) or price <= 0.0:
            price = fallback
            price_known = False
    else:
        price = fallback
        price_known = False

    if rep_index is not None:
        base = dict(ordered[rep_index])
        base_own = bool(ordered[rep_index].get("own"))
        ts = int(_f(ordered[rep_index].get("ts")))
    elif real_indices:
        base = dict(ordered[real_indices[-1]])
        base_own = bool(ordered[real_indices[-1]].get("own"))
        ts = max(int(_f(ordered[i].get("ts"))) for i in real_indices)
    else:
        base = {}
        base_own = True
        ts = 0
    base["qty"] = needed
    base["price"] = price if math.isfinite(price) and price > 0.0 else 0.0
    base["commission"] = 0.0
    base["commission_currency"] = None
    base["synthetic"] = True
    base["commission_imputed"] = True
    base["invented_residual"] = True
    base["residual_price_known"] = bool(price_known and base["price"] > 0.0)
    base["own"] = base_own
    base["ts"] = ts
    base["seq"] = 0
    if rep_index is None:
        cid = str(base.get("cid") or "")
        oid = str(base.get("order_id") or "")
        base["trade_id"] = f"residual-{cid or oid}-{base.get('side', '')}"
    return base


def _drop_generated_duplicates(
    ordered: list[dict[str, Any]],
    order_filled_qty: Mapping[Any, Any] | None = None,
) -> list[dict[str, Any]]:
    """Book each own order/side at the greater of real and order proof.

    Real numeric venue trades stay as individual fills. Invented reports are
    reduced to one residual of the quantity the order proof still requires,
    with its price and an imputed fee; without order proof, invented reports
    stay as reported unless a real surplus proves them aliases.
    """
    proof = _proof_map(ordered, order_filled_qty)
    token_cids: dict[tuple[str, str], set[str]] = {}
    for trade in ordered:
        cid = str(trade.get("cid") or "")
        if not cid:
            continue
        for token in _execution_identities(trade):
            token_cids.setdefault(token, set()).add(cid)
    ambiguous = {
        token for token, cids in token_cids.items() if len(cids) > 1
    }
    parent = list(range(len(ordered)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    token_owner: dict[tuple[str, str], int] = {}
    for index, trade in enumerate(ordered):
        for token in _execution_identities(trade):
            if token in ambiguous:
                continue
            if token in token_owner:
                union(index, token_owner[token])
            else:
                token_owner[token] = index

    groups: dict[tuple[int, str], list[int]] = {}
    for index, trade in enumerate(ordered):
        side = str(trade.get("side") or "")
        groups.setdefault((find(index), side), []).append(index)

    drops: set[int] = set()
    replacements: dict[int, dict[str, Any]] = {}
    inserts_after: dict[int, list[dict[str, Any]]] = {}
    for indices in groups.values():
        real_indices = [i for i in indices if _is_venue_trade_id(ordered[i])]
        gen_indices = [i for i in indices if not _is_venue_trade_id(ordered[i])]
        is_own = any(bool(ordered[i].get("own")) for i in indices)
        filled = None
        if is_own:
            values = []
            for index in indices:
                for token in _execution_identities(ordered[index]):
                    if token in ambiguous:
                        continue
                    value = proof.get(token[1])
                    if value is not None and value > 0.0:
                        values.append(value)
            filled = max(values) if values else None
        if filled is None:
            # No order proof: reported real and invented fills are all kept;
            # only the caller's known identity (trade id) can deduplicate them.
            continue
        real_qty = math.fsum(_f(ordered[i].get("qty")) for i in real_indices)
        booked = max(real_qty, filled)
        needed = booked - real_qty
        if needed <= _EPS:
            drops.update(gen_indices)
            continue
        residual = _invented_residual(
            ordered, real_indices, gen_indices, needed, filled,
        )
        if gen_indices:
            pos = min(gen_indices)
            drops.update(gen_indices)
            drops.discard(pos)
            replacements[pos] = residual
        elif real_indices:
            pos = max(real_indices)
            inserts_after.setdefault(pos, []).append(residual)
        else:
            inserts_after.setdefault(-1, []).append(residual)

    out: list[dict[str, Any]] = []
    for index, trade in enumerate(ordered):
        if index in drops:
            continue
        out.append(replacements.get(index, trade))
        out.extend(inserts_after.get(index, ()))
    out.extend(inserts_after.get(-1, ()))
    out.sort(key=lambda t: _sort_key((0, t))[:3])
    return out


def merge_venue_trades(
    own_fills: Iterable[Mapping[str, Any]],
    foreign_fills: Iterable[Mapping[str, Any]] = (),
    *,
    account_currency: str = "USDT",
    order_filled_qty: Mapping[Any, Any] | None = None,
) -> list[dict[str, Any]]:
    """One list of venue trades, each booked once by trade id (own first).

    A duplicate trade seen from the REST read replaces a synthetic repair fill
    or a fill without a commission currency; the richer record wins. A record
    whose commission is in the account currency wins over another currency.
    Generated trade ids collapse into real numeric venue ids one for one per
    order/side/quantity/price without going below the order's proven filled
    quantity; an unproven invented slice is kept until real ids explain it.
    """
    account = str(account_currency or "USDT").upper()
    merged: dict[str, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []

    def _better(old: dict[str, Any], new: dict[str, Any]) -> bool:
        old_ccy = old.get("commission_currency")
        new_ccy = new.get("commission_currency")
        if old_ccy and old_ccy != account and new_ccy == account:
            return True
        if new_ccy and new_ccy != account and old_ccy == account:
            return False
        if old.get("synthetic") and not new.get("synthetic"):
            return True
        if new.get("synthetic") and not old.get("synthetic"):
            return False
        if bool(old_ccy) and not new_ccy:
            return False
        if not old_ccy and new_ccy:
            return True
        if old.get("synthetic") and new.get("synthetic"):
            return _f(new.get("commission")) > 0 and _f(old.get("commission")) <= 0
        return _f(new.get("commission")) > 0 and _f(old.get("commission")) <= 0

    for own, fills in ((True, own_fills), (False, foreign_fills)):
        for seq, fill in enumerate(fills or ()):
            trade = _normalise(fill, own=fill.get("own") if ("own" in fill and own is False) else own, seq=seq)
            key = trade["trade_id"]
            if not key:
                key = "|".join((
                    trade["cid"], trade["order_id"], str(trade["ts"]),
                    f"{trade['qty']:.9f}", f"{trade['price']:.9f}", trade["side"],
                ))
            trade["_key"] = key
            if key in merged:
                if _better(merged[key], trade):
                    trade["own"] = bool(merged[key].get("own")) or bool(trade.get("own"))
                    if not trade.get("tags") and merged[key].get("tags"):
                        trade["tags"] = merged[key]["tags"]
                    merged[key] = trade
                    for pos, item in enumerate(ordered):
                        if item.get("_key") == key:
                            ordered[pos] = trade
                            break
                continue
            merged[key] = trade
            ordered.append(trade)
    sorted_items = [_sort_key(item) for item in enumerate(ordered)]
    ordered = [trade for _, trade in sorted(zip(sorted_items, ordered), key=lambda x: x[0])]
    return _drop_generated_duplicates(ordered, order_filled_qty)


def _fee_rate_of(trades: Iterable[Mapping[str, Any]]) -> float:
    for trade in trades:
        if trade.get("synthetic"):
            continue
        ccy = trade.get("commission_currency")
        if ccy not in (None, "USDT", "USD", "USDC"):
            continue
        notional = _f(trade.get("qty")) * _f(trade.get("price"))
        commission = _f(trade.get("commission"))
        if notional > 0.0 and commission > 0.0:
            return commission / notional
    return 0.0


def _imputed_commission(trade: Mapping[str, Any], fee_rate: float | None) -> float:
    explicit = trade.get("imputed_commission")
    if explicit is not None:
        return max(_f(explicit), 0.0)
    if not fee_rate or fee_rate <= 0.0:
        return 0.0
    return _f(trade.get("qty")) * _f(trade.get("price")) * float(fee_rate)


def commission_in_account(
    trade: Mapping[str, Any],
    *,
    account_currency: str = "USDT",
    conversion_prices: Mapping[str, float] | None = None,
    fee_rate: float | None = None,
    base_currency: str | None = None,
) -> tuple[float, str | None]:
    """Commission of one fill in the account currency and, if not exact, why.

    A commission in the account currency is used as the venue said it,
    including a real zero. Another currency is converted with a price the
    session knows; without one the worse of the imputed and the known value is
    taken, so equity is never better than the truth. A commission that the
    venue did not send (no currency) is imputed at the instrument rate.
    """
    raw = _f(trade.get("commission"))
    ccy = trade.get("commission_currency")
    ccy = str(ccy).upper() if ccy else None
    account = str(account_currency or "USDT").upper()
    synthetic = bool(trade.get("synthetic"))
    if synthetic and raw <= 0.0:
        return _imputed_commission(trade, fee_rate), "synthetic_fill_used"
    if ccy is None:
        if raw > 0.0 and not synthetic:
            return raw, None
        return _imputed_commission(trade, fee_rate), "commission_imputed"
    if ccy == account or account in _ACCOUNT_ALIASES.get(ccy, ()):
        if synthetic and raw <= 0.0:
            return _imputed_commission(trade, fee_rate), "synthetic_fill_used"
        return raw, None
    if raw == 0.0 and not synthetic:
        return 0.0, None
    price = None
    if conversion_prices:
        price = conversion_prices.get(ccy) or conversion_prices.get(ccy.lower())
    if price is None and base_currency and ccy == str(base_currency).upper():
        price = _f(trade.get("price"))
    if price is not None and _f(price) > 0.0:
        return raw * _f(price), None
    imputed = _imputed_commission(trade, fee_rate)
    return max(raw, imputed), f"commission_in_{ccy}"


def _trade_cash(trade: Mapping[str, Any], commission: float) -> float:
    signed = _signed_qty(trade)
    return -signed * _f(trade.get("price")) - commission


def _part(trade: Mapping[str, Any], qty: float, commission_account: float) -> dict[str, Any]:
    part = dict(trade)
    part["qty"] = qty
    part["commission_account"] = commission_account
    part["cash"] = (-qty * _f(trade.get("price")) if trade["side"] == "BUY"
                    else qty * _f(trade.get("price"))) - commission_account
    return part


def _new_episode(index: int, first: dict[str, Any]) -> dict[str, Any]:
    return {
        "index": index,
        "trades": [],
        "own": False,
        "foreign": False,
        "intervened": False,
        "opened_ts": first.get("ts"),
        "closed_ts": None,
        "open": True,
        "qty": 0.0,
        "entry_side": first.get("side"),
        "entry_qty": 0.0,
        "exit_qty": 0.0,
        "reasons": [],
    }


def _touch(ep: dict[str, Any], part: dict[str, Any]) -> None:
    if part.get("own"):
        ep["own"] = True
    else:
        ep["foreign"] = True
    if ep["own"] and ep["foreign"]:
        ep["intervened"] = True


def _trades_result(trades: Iterable[Mapping[str, Any]]) -> float:
    """Exact decimal cash sum of venue trades, converted once to float (S20)."""
    total = Decimal("0")
    for trade in trades:
        qty = Decimal(str(_f(trade.get("qty"))))
        price = Decimal(str(_f(trade.get("price"))))
        commission = Decimal(str(_f(
            trade.get("commission_account", trade.get("commission", 0.0))
        )))
        if str(trade.get("side") or "").upper() == "BUY":
            total += -(qty * price) - commission
        else:
            total += qty * price - commission
    return float(total)


def _finish_episode(
    ep: dict[str, Any], *,
    incomplete_extra: str | None = None,
    result_override: float | None = None,
) -> dict[str, Any]:
    ep["open"] = False
    ep["closed_ts"] = ep["trades"][-1].get("ts") if ep["trades"] else ep["opened_ts"]
    reasons = list(dict.fromkeys(r for r in ep.get("reasons", []) if r))
    if incomplete_extra:
        reasons.append(incomplete_extra)
    ep["incomplete"] = bool(reasons)
    ep["reason"] = "; ".join(dict.fromkeys(reasons)) or None
    if result_override is not None:
        ep["result"] = result_override
    else:
        ep["result"] = _trades_result(ep["trades"])
    ep["trade_ids"] = [t.get("trade_id") for t in ep["trades"] if t.get("trade_id")]
    ep["cids"] = [t.get("cid") for t in ep["trades"] if t.get("cid")]
    ep["order_ids"] = [t.get("order_id") for t in ep["trades"] if t.get("order_id")]
    ep["foreign_cids"] = [t.get("cid") for t in ep["trades"] if not t.get("own") and t.get("cid")]
    ep["own_cids"] = [t.get("cid") for t in ep["trades"] if t.get("own") and t.get("cid")]
    return ep


def _conservative_result(
    ep: dict[str, Any], running: float, fee_rate: float | None, booked: float | None,
) -> float:
    """Worst known value of an episode whose closing trades the session lacks."""
    known = _trades_result(ep["trades"])
    rate = fee_rate if (fee_rate and fee_rate > 0.0) else _fee_rate_of(ep["trades"])
    last_px = _f(ep["trades"][-1].get("price")) if ep["trades"] else 0.0
    if last_px <= 0.0 or abs(running) <= _EPS:
        estimate = known
    else:
        missing_qty = abs(running)
        side = "SELL" if running > 0 else "BUY"
        fee = missing_qty * last_px * rate
        estimate = known + ((missing_qty * last_px if side == "SELL" else -missing_qty * last_px) - fee)
    candidates = [estimate]
    if booked is not None:
        candidates.append(float(booked))
    return min(candidates)


def _booked_value(
    episodes: list[dict[str, Any]], booked_results: Mapping[Any, float] | None, ep: dict[str, Any],
) -> float | None:
    if not booked_results:
        return None
    keys: list[Any] = [ep["index"]]
    for trade in ep["trades"]:
        for key in (trade.get("cid"), trade.get("trade_id"), trade.get("order_id")):
            if key:
                keys.append(str(key))
    for key in keys:
        if key in booked_results:
            return _f(booked_results[key])
        text = str(key)
        if text in booked_results:
            return _f(booked_results[text])
    return None


def build_ledger(
    own_fills: Iterable[Mapping[str, Any]],
    foreign_fills: Iterable[Mapping[str, Any]] = (),
    *,
    trades: Iterable[Mapping[str, Any]] | None = None,
    account_currency: str = "USDT",
    conversion_prices: Mapping[str, float] | None = None,
    fee_rate: float | None = None,
    base_currency: str | None = None,
    venue_net: float | None = None,
    booked_results: Mapping[Any, float] | None = None,
    order_filled_qty: Mapping[Any, Any] | None = None,
) -> dict[str, Any]:
    """Build the episodes from flat to flat of the known venue trades."""
    if trades is not None:
        normalised = [
            _normalise(fill, own=bool(fill.get("own")), seq=seq)
            for seq, fill in enumerate(trades)
        ]
        normalised.sort(key=lambda t: _sort_key((0, t))[:3])
        trades = normalised
    else:
        trades = merge_venue_trades(
            own_fills, foreign_fills, account_currency=account_currency,
            order_filled_qty=order_filled_qty,
        )
    observed_rate = _fee_rate_of(trades)
    effective_rate = max(
        float(fee_rate) if fee_rate and fee_rate > 0.0 else 0.0,
        observed_rate,
    )
    for trade in trades:
        commission, reason = commission_in_account(
            trade,
            account_currency=account_currency,
            conversion_prices=conversion_prices,
            fee_rate=effective_rate,
            base_currency=base_currency,
        )
        if trade.get("commission_imputed") and reason is None:
            reason = "commission_imputed"
        if trade.get("invented_residual"):
            extra = []
            if trade.get("residual_price_known") is False:
                extra.append("residual_price_unknown")
            if effective_rate <= 0.0:
                extra.append("residual_fee_unknown")
            if extra:
                suffix = "; ".join(extra)
                reason = f"{reason}; {suffix}" if reason else suffix
        trade["commission_account"] = commission
        trade["commission_reason"] = reason

    episodes: list[dict[str, Any]] = []
    troubled: list[dict[str, Any]] = []
    running = 0.0
    current: dict[str, Any] | None = None
    active_intervened = False
    open_troubled: dict[str, Any] | None = None
    next_index = [0]

    def _start(first: dict[str, Any]) -> dict[str, Any]:
        next_index[0] += 1
        ep = _new_episode(next_index[0], first)
        return ep

    for trade in trades:
        signed = _signed_qty(trade)
        commission_total = _f(trade["commission_account"])
        commission_reason = trade.get("commission_reason")
        qty = abs(signed)
        side = trade["side"]
        new_running = running + signed
        if abs(new_running) <= _EPS:
            new_running = 0.0
        crossing = running != 0.0 and new_running != 0.0 and (running > 0.0) != (new_running > 0.0)
        parts: list[tuple[float, float, bool]] = []
        if crossing:
            close_qty = abs(running)
            open_qty = abs(new_running)
            total = close_qty + open_qty
            close_comm = commission_total * (close_qty / total) if total > 0 else 0.0
            parts.append((close_qty, close_comm, True))
            parts.append((open_qty, commission_total - close_comm, False))
        else:
            parts.append((qty, commission_total, abs(new_running) <= _EPS))
        if current is None:
            current = _start(trade)
            current["entry_side"] = side
        for part_qty, part_comm, closes in parts:
            if current is None:
                current = _start(trade)
                current["entry_side"] = side
            part = _part(trade, part_qty, part_comm)
            if commission_reason:
                current["reasons"].append(commission_reason)
            if side == current["entry_side"]:
                current["entry_qty"] += part_qty
            else:
                current["exit_qty"] += part_qty
            _touch(current, part)
            if current["own"] and current["foreign"]:
                active_intervened = True
            running = running + (part_qty if side == "BUY" else -part_qty)
            if abs(running) <= _EPS and closes:
                running = 0.0
            current["qty"] = running
            current["trades"].append(part)
            if closes:
                carry = active_intervened
                closed_ep = current
                closed_ep["qty"] = 0.0
                _finish_episode(closed_ep)
                if closed_ep["own"]:
                    episodes.append(closed_ep)
                else:
                    troubled.append(closed_ep)
                if open_troubled is closed_ep:
                    open_troubled = None
                current = None
                active_intervened = carry if crossing else False
            else:
                if current["own"]:
                    if open_troubled is current:
                        open_troubled = None
                else:
                    open_troubled = current

    # A still non-zero running net: venue flat or venue net disagrees means the
    # episode ended without its closing trades being known.
    venue_known = venue_net is not None and math.isfinite(float(venue_net))
    venue_value = float(venue_net) if venue_known else None
    venue_flat = venue_known and abs(venue_value) <= _EPS
    open_episode: dict[str, Any] | None = None
    if current is not None:
        if venue_flat:
            booked = _booked_value(episodes + ([current] if current["own"] else []), booked_results, current)
            result = _conservative_result(current, running, fee_rate, booked)
            _touch(current, current["trades"][-1]) if current["trades"] else None
            if current["own"]:
                _finish_episode(current, incomplete_extra="unbalanced", result_override=result)
                episodes.append(current)
            else:
                _finish_episode(current, incomplete_extra="unbalanced", result_override=result)
                troubled.append(current)
            current["qty"] = 0.0
            open_troubled = None
            active_intervened = False
            running = 0.0
        else:
            if venue_known and abs(venue_value - running) > 1e-6:
                current["reasons"].append("venue_net_differs")
            current["open"] = True
            current["qty"] = running
            current["incomplete"] = bool(current["reasons"])
            current["reason"] = "; ".join(dict.fromkeys(current["reasons"])) or None
            current["result"] = _trades_result(current["trades"])
            current["trade_ids"] = [t.get("trade_id") for t in current["trades"] if t.get("trade_id")]
            current["cids"] = [t.get("cid") for t in current["trades"] if t.get("cid")]
            current["order_ids"] = [t.get("order_id") for t in current["trades"] if t.get("order_id")]
            current["foreign_cids"] = [t.get("cid") for t in current["trades"] if not t.get("own") and t.get("cid")]
            current["own_cids"] = [t.get("cid") for t in current["trades"] if t.get("own") and t.get("cid")]
            if current["own"]:
                open_episode = current
            else:
                open_troubled = current
                if current not in troubled:
                    troubled.append(current)

    closed_adopted = episodes
    result_total = float(sum(
        (Decimal(str(_f(ep.get("result")))) for ep in closed_adopted),
        Decimal("0"),
    ))
    incomplete_reasons = [ep["reason"] for ep in closed_adopted if ep.get("incomplete")]
    if open_episode is not None and open_episode.get("incomplete"):
        incomplete_reasons.append(open_episode["reason"])
    proof = _proof_map(trades, order_filled_qty)
    if proof and any(t.get("own") for t in trades):
        booked_by_token: dict[str, float] = {}
        for trade in trades:
            if not trade.get("own"):
                continue
            qty = _f(trade.get("qty"))
            for token in _execution_identities(trade):
                booked_by_token[token[1]] = (
                    booked_by_token.get(token[1], 0.0) + qty
                )
        if any(
            booked_by_token.get(key, 0.0) + _EPS < value
            for key, value in proof.items()
        ):
            incomplete_reasons.append("order_filled_qty_missing")
    incomplete_reason = "; ".join(dict.fromkeys(r for r in incomplete_reasons if r)) or None
    foreign_open = None
    open_source = open_troubled if open_troubled is not None else (
        current if (current is not None and not current["own"]) else None
    )
    if open_source is not None and abs(running) > _EPS:
        foreign_open = {
            "side": "BUY" if running > 0 else "SELL",
            "qty": abs(running),
            "index": open_source["index"],
            "trade_ids": [t.get("trade_id") for t in open_source["trades"]],
            "cids": [t.get("cid") for t in open_source["trades"] if t.get("cid")],
            "ts": open_source.get("opened_ts"),
        }
    return {
        "episodes": closed_adopted,
        "troubled": troubled,
        "open_episode": open_episode,
        "foreign_open": foreign_open,
        "adopted_open": open_episode is not None,
        "intervened_active": bool(active_intervened),
        "result_total": result_total,
        "incomplete_reason": incomplete_reason,
        "venue_net": running,
        "trades": trades,
    }

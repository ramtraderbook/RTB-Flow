"""Private mark-source identity export helper.

Pure stdlib: no backend imports, no IO, no logging and no clock reads. The
helper holds an immutable, in-memory snapshot of the mark-price identity the
live transport is currently publishing, together with a monotonic generation
stamp that invalidates queued events from a previous connection or a previous
configuration.

The configured labels describe the REQUESTED transport (derived from the
selected WS URLs), never an accepted subscription and never live freshness.
A snapshot is only produced after a valid raw mark event is observed.
"""
from __future__ import annotations

import ipaddress
import math
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit

_ALLOWED_HOSTS: dict[str, str] = {
    "fstream.binance.com": "mainnet",
    "stream.binancefuture.com": "testnet",
}
_MAX_SYMBOL_LEN = 32


def is_loopback_host(host: object) -> bool:
    """True only for numeric loopback peers (IPv4, IPv6 or IPv4-mapped)."""
    if type(host) is not str or not 0 < len(host) <= 64:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if address.is_loopback:
        return True
    mapped = getattr(address, "ipv4_mapped", None)
    return bool(mapped is not None and mapped.is_loopback)


def _valid_symbol(symbol: object) -> bool:
    return (
        type(symbol) is str
        and 0 < len(symbol) <= _MAX_SYMBOL_LEN
        and symbol.isascii()
        and symbol.isalnum()
    )


def _valid_event_time(value: object) -> bool:
    return type(value) is int and 0 < value <= 2**53 - 1


def _valid_mark(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        numeric = float(value)
    except (ValueError, TypeError, OverflowError):
        return False
    return math.isfinite(numeric) and numeric > 0


def valid_raw_mark(value: object) -> bool:
    """Validate raw wire price without changing the legacy float conversion."""
    if type(value) is str:
        if not 0 < len(value) <= 64 or re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value) is None:
            return False
        return _valid_mark(float(value))
    return _valid_mark(value)


def validate_stream_urls(urls: object) -> tuple[str, str, str] | None:
    """Derive financial market from bounded, selected USD-M endpoint URLs.

    This describes configuration only, not venue or subscription attestation.
    """
    if type(urls) not in (list, tuple) or not 0 < len(urls) <= 8:
        return None
    symbols: set[str] = set()
    environments: set[str] = set()
    has_mark = False
    try:
        for url in urls:
            if type(url) is not str or not 0 < len(url) <= 4096:
                return None
            if not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in url):
                return None
            parsed = urlsplit(url)
            if (
                parsed.scheme != "wss" or parsed.username is not None
                or parsed.password is not None or parsed.fragment
                or parsed.port not in (None, 443)
                or parsed.path not in {"/stream", "/market/stream", "/public/stream"}
            ):
                return None
            host = parsed.hostname or ""
            if parsed.netloc.lower() not in {host, f"{host}:443"}:
                return None
            environment = _ALLOWED_HOSTS.get(host)
            if environment is None:
                return None
            environments.add(environment)
            query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=8)
            if set(query) != {"streams"} or len(query["streams"]) != 1:
                return None
            entries = query["streams"][0].split("/")
            if not 0 < len(entries) <= 32:
                return None
            for entry in entries:
                raw_symbol, separator, stream = entry.partition("@")
                if not separator or not _valid_symbol(raw_symbol):
                    return None
                if stream not in {"aggTrade", "depth@100ms", "markPrice", "markPrice@1s", "forceOrder"}:
                    return None
                symbols.add(raw_symbol.upper())
                has_mark |= stream in {"markPrice", "markPrice@1s"}
    except (ValueError, TypeError, OverflowError):
        return None
    if len(symbols) != 1 or len(environments) != 1 or not has_mark:
        return None
    return next(iter(symbols)), next(iter(environments)), "binance-usdm-futures"


@dataclass(frozen=True, slots=True)
class _Snapshot:
    observed_symbol: str
    event_time_ms: int
    mark_price: float
    generation: int


class MarkSourceExporter:
    """In-memory export state with a monotonic epoch guard."""

    def __init__(self) -> None:
        self._configured = False
        self._configured_symbol: str | None = None
        self._configured_environment: str | None = None
        self._configured_market: str | None = None
        self._snapshot: _Snapshot | None = None
        self._reason = "not_configured"
        self._counter = 0
        self._invalidated_through = 0
        self._highwater = 0

    @property
    def configured(self) -> bool:
        return self._configured

    @property
    def configured_symbol(self) -> str | None:
        return self._configured_symbol

    @property
    def configured_environment(self) -> str | None:
        return self._configured_environment

    @property
    def configured_market(self) -> str | None:
        return self._configured_market

    def configure(self, urls: object) -> None:
        """Configure once from the selected WS URLs; invalidate the epoch."""
        validated = validate_stream_urls(urls)
        self._invalidated_through = max(self._invalidated_through, self._counter)
        self._snapshot = None
        self._highwater = 0
        if validated is None:
            self._configured = False
            self._configured_symbol = None
            self._configured_environment = None
            self._configured_market = None
            self._reason = "unknown_endpoint"
            return
        symbol, environment, market = validated
        self._configured = True
        self._configured_symbol = symbol
        self._configured_environment = environment
        self._configured_market = market
        self._reason = "no_mark_event_yet"

    def begin_connection(self) -> int:
        """Mint a fresh monotonic connection generation and clear the export."""
        self._invalidated_through = self._counter
        self._counter += 1
        self._highwater = 0
        self._snapshot = None
        self._reason = "no_mark_event_yet" if self._configured else "not_configured"
        return self._counter

    def on_transport_disconnect(self, generation: Any) -> None:
        """Retire only the current eligible epoch; late old cleanup is harmless."""
        if type(generation) is not int or generation != self._counter:
            return
        self._invalidated_through = self._counter
        self._snapshot = None
        self._reason = "source_disconnected"

    def is_current_generation(self, generation: Any) -> bool:
        """Indica si una invalidación pertenece a la conexión todavía elegible."""
        return (
            type(generation) is int
            and generation == self._counter
            and generation > self._invalidated_through
        )

    def invalidate_event(self, generation: Any, event_time_ms: Any = None) -> None:
        """Hide a failed event without erasing its ordering floor."""
        if type(generation) is not int or generation != self._counter:
            return
        if generation <= self._invalidated_through:
            return
        if _valid_event_time(event_time_ms):
            self._highwater = max(self._highwater, event_time_ms)
        self._snapshot = None
        self._reason = "invalid_event"

    def observe(
        self, *, symbol: Any, event_time_ms: Any, mark_price: Any, generation: Any,
    ) -> None:
        """Validate scalar input; only an explicitly minted current epoch is eligible."""
        if not self._configured:
            self._snapshot = None
            self._reason = "not_configured"
            return
        if type(generation) is not int or generation <= 0:
            self._snapshot = None
            self._reason = "invalid_event"
            return
        if generation != self._counter or generation <= self._invalidated_through:
            if self._snapshot is None:
                self._reason = "stale_generation"
            return

        reason = None
        if not _valid_symbol(symbol) or not _valid_event_time(event_time_ms) or not _valid_mark(mark_price):
            reason = "invalid_event"
        elif symbol.upper() != self._configured_symbol:
            reason = "symbol_mismatch"
        if reason:
            self.invalidate_event(generation, event_time_ms)
            self._reason = reason
            return

        numeric_mark = float(mark_price)
        if event_time_ms <= self._highwater:
            current = self._snapshot
            if (
                event_time_ms == self._highwater and current is not None
                and (current.observed_symbol != symbol or current.mark_price != numeric_mark)
            ):
                self._snapshot = None
                self._reason = "event_conflict"
            return
        self._highwater = event_time_ms
        self._snapshot = _Snapshot(symbol, event_time_ms, numeric_mark, generation)
        self._reason = None

    def snapshot(self) -> tuple[dict[str, object] | None, str | None]:
        """Return ``(payload, None)`` or ``(None, reason)`` — never cached."""
        current = self._snapshot
        if current is None:
            return None, self._reason
        return (
            {
                "configured_symbol": self._configured_symbol,
                "configured_environment": self._configured_environment,
                "configured_market": self._configured_market,
                "observed_symbol": current.observed_symbol,
                "event_time_ms": current.event_time_ms,
                "mark_price": current.mark_price,
                "source_generation": current.generation,
            },
            None,
        )

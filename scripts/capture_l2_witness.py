"""Captura independiente del L2 público BTCUSDT USD-M, sin runtime de RTB."""

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from contextlib import suppress
from decimal import Decimal
from pathlib import Path
from typing import BinaryIO

WS_URL = "wss://fstream.binance.com/public/ws/btcusdt@depth@100ms"
REST_URL = "https://fapi.binance.com/fapi/v1/depth?symbol=BTCUSDT&limit=1000"
MIN_FREE = 100 << 30
MAX_JOURNAL = 256 << 20
MAX_MESSAGE = 2 << 20
MAX_SECONDS = 900
WS_IDLE_SECONDS = 5
REST_SECONDS = 5
DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]+)?\Z")
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"{prefix}{n}" for prefix in ("COM", "LPT") for n in range(10))}


class CaptureError(Exception):
    """La salida no sirve como testigo completo."""


def _free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def _guard(path: Path, incoming: int = 0) -> None:
    if _free_bytes(path) < MIN_FREE + incoming:
        raise CaptureError("free space would fall below 100 GiB")


def _open_stream():
    from websockets.asyncio.client import connect

    class DirectConnect(connect):
        def process_redirect(self, exc):
            return exc  # Un solo endpoint; sin redirecciones ni reconexión.

    return DirectConnect(WS_URL, proxy=None, open_timeout=5, close_timeout=2,
                         max_size=MAX_MESSAGE, max_queue=16, compression=None)


async def _fetch_snapshot() -> tuple[int, bytes]:
    import httpx

    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        async with client.stream("GET", REST_URL, headers={"Accept-Encoding": "identity"}) as response:
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise CaptureError("unexpected REST content encoding")
            body = bytearray()
            async for chunk in response.aiter_raw():
                if len(body) + len(chunk) > MAX_MESSAGE:
                    raise CaptureError("REST response exceeds size limit")
                body.extend(chunk)
            return response.status_code, bytes(body)


def _line(record: dict) -> bytes:
    return (json.dumps(record, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")


def _clocks() -> tuple[int, int]:
    return time.time_ns(), time.monotonic_ns()


class Journal:
    def __init__(self, path: Path, file: BinaryIO):
        self.path = path
        self.file = file
        self.bytes = 0
        self.digest = hashlib.sha256()

    def write(self, kind: str, *, stamp: tuple[int, int] | None = None, **fields) -> None:
        utc, monotonic = stamp if stamp is not None else _clocks()
        row = _line(dict(kind=kind, connection=1, utc_ns=utc, monotonic_ns=monotonic, **fields))
        if self.bytes + len(row) > MAX_JOURNAL:
            raise CaptureError("journal exceeds size limit")
        _guard(self.path.parent, len(row))
        if self.file.write(row) != len(row):
            raise CaptureError("short journal write")
        self.bytes += len(row)
        self.digest.update(row)


def _payload(raw: str | bytes, *, text: bool = True) -> tuple[dict, str | None]:
    # El texto JSON escapado es reversible; los binarios inválidos quedan en base64.
    if isinstance(raw, str):
        return {"raw": raw}, raw
    if text:
        try:
            decoded = raw.decode("utf-8")
            return {"raw": decoded}, decoded
        except UnicodeDecodeError:
            pass
    return {"raw_base64": base64.b64encode(raw).decode("ascii")}, None


def _unique_object(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _positive_int(value: object) -> bool:
    return type(value) is int and value > 0


def _levels_by_price(levels: object, *, snapshot: bool) -> dict[Decimal, Decimal]:
    if not isinstance(levels, list) or (snapshot and not levels):
        raise ValueError("invalid levels")
    parsed: dict[Decimal, Decimal] = {}
    for pair in levels:
        if (not isinstance(pair, list) or len(pair) != 2
                or not all(isinstance(value, str) and DECIMAL.fullmatch(value) for value in pair)):
            raise ValueError("invalid level")
        price, qty = map(Decimal, pair)
        if not price or (snapshot and not qty):
            raise ValueError("invalid level price or quantity")
        if parsed.setdefault(price, qty) != qty:
            raise ValueError("conflicting quantities at one price")
    return parsed


def _ws_fields(text: str | None) -> dict:
    value = json.loads(text or "", object_pairs_hook=_unique_object)
    if not isinstance(value, dict) or value.get("e") != "depthUpdate" or value.get("s") != "BTCUSDT":
        raise ValueError("not a BTCUSDT depth update")
    ids = {key: value.get(key) for key in ("U", "u", "pu", "E", "T")}
    if not all(map(_positive_int, ids.values())) or ids["U"] > ids["u"] or ids["pu"] >= ids["u"]:
        raise ValueError("invalid IDs or timestamps")
    for side in ("b", "a"):
        _levels_by_price(value.get(side), snapshot=False)
    return ids


async def _record_snapshot(journal: Journal, deadline: float) -> int:
    loop = asyncio.get_running_loop()
    journal.write("rest_request", url=REST_URL)
    rest_deadline = loop.time() + REST_SECONDS
    try:
        async with asyncio.timeout_at(rest_deadline):
            status, body = await _fetch_snapshot()
    except TimeoutError as exc:
        raise CaptureError("REST timeout") from exc
    completed = loop.time()  # Un timer asyncio no interrumpe trabajo síncrono.
    stamp = _clocks()
    payload, text = _payload(body)
    fields = dict(stamp=stamp, status=status, **payload)
    if completed >= min(deadline, rest_deadline):
        journal.write("rest_response", **fields)
        raise CaptureError("REST did not finish in the capture window" if deadline <= rest_deadline else "REST timeout")
    if status != 200:
        journal.write("rest_response", **fields)
        raise CaptureError(f"REST status {status}")
    try:
        value = json.loads(text or "", object_pairs_hook=_unique_object)
        if not isinstance(value, dict) or not _positive_int(value.get("lastUpdateId")):
            raise ValueError("invalid snapshot")
        bids = _levels_by_price(value.get("bids"), snapshot=True)
        asks = _levels_by_price(value.get("asks"), snapshot=True)
        if max(bids) >= min(asks):
            raise ValueError("crossed or locked snapshot")
    except (ValueError, RecursionError) as exc:
        journal.write("rest_response", **fields)
        raise CaptureError("invalid REST depth response") from exc
    journal.write("rest_response", lastUpdateId=value["lastUpdateId"], **fields)
    if loop.time() >= deadline:
        raise CaptureError("REST did not finish in the capture window")
    return value["lastUpdateId"]


async def _read_window(stream, journal: Journal, seconds: int) -> tuple[int, int, int]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    idle_deadline = loop.time() + WS_IDLE_SECONDS
    last_u = count = 0
    seed = None
    try:
        while True:
            cutoff = min(deadline, idle_deadline)
            if loop.time() >= cutoff:
                raise CaptureError("WS processing exceeded capture deadline")
            timer = asyncio.timeout_at(cutoff)
            try:
                async with timer:
                    message = await stream.recv()
            except TimeoutError:
                if not timer.expired():
                    raise
                if idle_deadline <= deadline:
                    raise CaptureError("WS idle timeout") from None
                break
            stamp = _clocks()
            received = loop.time()
            idle_deadline = received + WS_IDLE_SECONDS
            payload, text = _payload(message, text=isinstance(message, str))
            try:
                fields = _ws_fields(text)
            except (ValueError, RecursionError) as exc:
                journal.write("ws_message", stamp=stamp, **payload)
                raise CaptureError("invalid WS depth message") from exc
            journal.write("ws_message", stamp=stamp, **fields, **payload)
            if received >= cutoff:
                raise CaptureError("WS delivery exceeded capture deadline")
            if last_u and (fields["pu"] != last_u or fields["u"] <= last_u):
                raise CaptureError("WS sequence break")
            last_u = fields["u"]
            count += 1
            if seed is None:
                seed = asyncio.create_task(_record_snapshot(journal, deadline))
            elif seed.done():
                seed.result()  # Propaga un fallo de REST sin esperar el fin de ventana.
            await asyncio.sleep(0)  # recv() con mensajes en cola puede no ceder el loop.
        if seed is None:
            raise CaptureError("no WS depth message")
        if not seed.done():
            raise CaptureError("REST did not finish in the capture window")
        return seed.result(), last_u, count
    finally:
        if seed is not None:
            if not seed.done():
                seed.cancel()
            await asyncio.gather(seed, return_exceptions=True)


def _bridge(path: Path, seed: int) -> int:
    with path.open("rb") as file:
        for line in file:
            row = json.loads(line)
            if row["kind"] == "ws_message" and row["u"] > seed:
                if row["pu"] == seed or row["pu"] < seed and row["U"] <= seed:
                    return row["u"]
                break
    raise CaptureError("no WS bridge to REST lastUpdateId")


async def _capture(journal: Journal, seconds: int) -> dict:
    opened = False
    close_stamp = None
    try:
        async with _open_stream() as stream:
            journal.write("ws_open", url=WS_URL)
            opened = True
            seed, last_u, count = await _read_window(stream, journal, seconds)
        close_stamp = _clocks()
        bridge = _bridge(journal.path, seed)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, CaptureError) else f"connection failed: {type(exc).__name__}"
        if opened:
            with suppress(CaptureError, OSError):
                journal.write("ws_close", stamp=close_stamp, reason=reason)
        raise CaptureError(reason) from exc
    journal.write("ws_close", stamp=close_stamp, reason="duration_elapsed")
    return dict(snapshot_last_update_id=seed, bridge_final_u=bridge, last_u=last_u, ws_messages=count)


def _verify_journal(journal: Journal) -> dict:
    size = 0
    digest = hashlib.sha256()
    with journal.path.open("rb") as file:
        for chunk in iter(lambda: file.read(1 << 20), b""):
            size += len(chunk)
            if size > journal.bytes:
                raise CaptureError("persisted journal does not match writes")
            digest.update(chunk)
    checksum = digest.hexdigest()
    if size != journal.bytes or checksum != journal.digest.hexdigest():
        raise CaptureError("persisted journal does not match writes")
    return dict(path=journal.path.name, bytes=size, sha256=checksum)


def _publish(root: Path, manifest: dict) -> Path:
    marker = root / "manifest.json"
    pending = root / "manifest.pending"
    row = _line(manifest)
    _guard(root, len(row))
    with pending.open("xb") as file:
        if file.write(row) != len(row):
            raise CaptureError("short manifest write")
        file.flush()
        os.fsync(file.fileno())
    _guard(root)
    os.link(pending, marker)  # Publicación atómica; nunca reemplaza un destino existente.
    with suppress(OSError):
        pending.unlink()
    return marker


def _run(name: str, seconds: int) -> Path:
    temp = Path(tempfile.gettempdir()).resolve(strict=True)
    if any((path / ".git").exists() for path in (temp, *temp.parents)):
        raise CaptureError("system temp is inside a Git worktree")
    _guard(temp)
    root = temp / name
    try:
        root.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise CaptureError("output already exists") from exc
    path = root / "capture.jsonl"
    with path.open("xb", buffering=0) as file:
        journal = Journal(path, file)
        summary = asyncio.run(_capture(journal, seconds))
        os.fsync(file.fileno())
    persisted = _verify_journal(journal)
    return _publish(root, dict(schema=1, status="complete", symbol="BTCUSDT", ws_url=WS_URL,
                               rest_url=REST_URL, requested_seconds=seconds, **summary, file=persisted))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--capture-live", action="store_true", help="opt in to public Binance WS and REST")
    parser.add_argument("--name", required=True, action="append",
                        help="new directory name under system temp (once, no overwrite)")
    parser.add_argument("--seconds", required=True, action="append", type=int,
                        help=f"WS window: 1 to {MAX_SECONDS} seconds (once)")
    args = parser.parse_args(argv)
    if not args.capture_live:
        parser.error("--capture-live is required; no network or output by default")
    if len(args.name) != 1:
        parser.error("--name must be provided exactly once")
    if len(args.seconds) != 1:
        parser.error("--seconds must be provided exactly once")
    name, seconds = args.name[0], args.seconds[0]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name) or name.upper() in RESERVED_NAMES:
        parser.error("--name must be a non-reserved alphanumeric name (hyphen/underscore allowed)")
    if not 1 <= seconds <= MAX_SECONDS:
        parser.error(f"--seconds must be between 1 and {MAX_SECONDS}")
    try:
        marker = _run(name, seconds)
    except (CaptureError, OSError, KeyboardInterrupt) as exc:
        reason = str(exc) if isinstance(exc, CaptureError) else type(exc).__name__
        print(f"Witness incomplete: {reason}", file=sys.stderr)
        return 1
    print(f"Witness complete: {marker}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

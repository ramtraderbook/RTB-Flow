"""One isolated T8 comparison; never an S6 verdict."""

import argparse
import asyncio
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from heapq import nlargest, nsmallest
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time

WS_URL = 'wss://fstream.binance.com/public/ws/btcusdt@depth@100ms'
REST_URL = 'https://fapi.binance.com/fapi/v1/depth?symbol=BTCUSDT&limit=1000'
ROOT = Path(__file__).resolve().parents[1]
WITNESS = ROOT / 'scripts/capture_l2_witness.py'
WITNESS_HASH = 'b9daf138dee1a125b63caae2155619daea2c4fc7a242bae695ad1640d1cd6882'
SECONDS = 600
MIN_OVERLAP = 590
RECHECK_SECONDS = 180
MIN_FREE = 100 << 30
MAX_BYTES = 256 << 20  # Each journal; also aggregate Parquet size at verification.
MAX_MESSAGE = 2 << 20
MAX_LINE = 2 * MAX_MESSAGE + 4096
MAX_FRAMES = 12_000
MAX_FRAME_LEVELS = 4096
MAX_LEVELS = 50_000
MAX_DETAILS = 30
MAX_SHARDS = 128
NS = 1_000_000_000
DECIMAL = re.compile(r'[0-9]+(?:\.[0-9]+)?\Z')


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def disk_guard(path, incoming=0):
    require(shutil.disk_usage(path).free >= MIN_FREE + incoming,
            'free space would fall below 100 GiB')


def digest(path, cap=MAX_BYTES):
    h, size = sha256(), 0
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            size += len(chunk)
            require(size <= cap, f'file too large: {path.name}')
            h.update(chunk)
    return dict(bytes=size, sha256=h.hexdigest())


def unique(pairs):
    out = dict(pairs)
    require(len(out) == len(pairs), 'duplicate JSON key')
    return out


def load_json(raw):
    return json.loads(raw, object_pairs_hook=unique)


def positive(value):
    return type(value) is int and value > 0


def book_levels(pairs, *, snapshot, limit, wire=True):
    require(len(pairs) <= limit and (not snapshot or pairs), 'invalid level count')
    levels = {}
    for p, q in pairs:
        if wire:
            require(all(isinstance(x, str) and len(x) <= 64 and DECIMAL.fullmatch(x)
                        for x in (p, q)), 'invalid decimal level')
        price, qty = Decimal(str(p)), Decimal(str(q))
        require(price.is_finite() and qty.is_finite() and price > 0 and qty >= 0
                and (not snapshot or qty > 0), 'invalid price or quantity')
        require(levels.setdefault(price, qty) == qty, 'conflicting level quantities')
    return levels


def snapshot(raw):
    value = load_json(raw)
    seed = value['lastUpdateId']
    require(positive(seed), 'invalid REST lastUpdateId')
    book = tuple(book_levels(value[k], snapshot=True, limit=1000) for k in ('bids', 'asks'))
    require(max(book[0]) < min(book[1]), 'crossed REST book')
    return seed, book


def ws_update(raw):
    value = load_json(raw)
    keys = ('U', 'u', 'pu', 'E', 'T')
    require(value['e'] == 'depthUpdate' and value['s'] == 'BTCUSDT'
            and all(positive(value[k]) for k in keys)
            and value['U'] <= value['u'] and value['pu'] < value['u'], 'invalid BTCUSDT depth frame')
    book = tuple(book_levels(value[k], snapshot=False, limit=MAX_FRAME_LEVELS) for k in ('b', 'a'))
    return value, book


def rows(path):
    require(path.stat().st_size <= MAX_BYTES, 'journal exceeds byte limit')
    with path.open('rb') as f:
        while line := f.readline(MAX_LINE + 1):
            require(len(line) <= MAX_LINE and line.endswith(b'\n'), 'invalid journal line length')
            yield load_json(line)


def inspect_wire(path, *, strict_post_seed, check=lambda: None):
    frames = {}
    opened = requested = received = closed = None
    last_stamp = last_u = last_t = first_u = 0
    max_idle_ns = 0
    seed = book = None
    for row in rows(path):
        check()
        ns, utc = row['monotonic_ns'], row['utc_ns']
        require(row['connection'] == 1 and positive(ns) and positive(utc)
                and ns >= last_stamp and closed is None, 'invalid journal order or clock')
        last_stamp = ns
        kind = row['kind']
        if kind == 'ws_open':
            require(opened is None and row['url'] == WS_URL, 'invalid WS open')
            opened = (ns, utc)
        elif kind == 'ws_message':
            require(opened and len(frames) < MAX_FRAMES, 'missing WS open or too many frames')
            value, _ = ws_update(row['raw'])
            u = value['u']
            require(all(row[k] == value[k] for k in ('U', 'u', 'pu', 'E', 'T')),
                    'journal header disagrees with raw WS frame')
            require(u > last_u and (not last_u or value['pu'] == last_u)
                    and value['T'] >= last_t, f'WS gap or timestamp regression at u={u}')
            max_idle_ns = max(max_idle_ns, ns - (frames[last_u][3] if last_u else opened[0]))
            frames[u] = (value['U'], value['pu'], value['T'], ns, utc)
            first_u = first_u or u
            last_u, last_t = u, value['T']
        elif kind == 'rest_request':
            require(frames and requested is None and row['url'] == REST_URL, 'invalid REST request')
            requested = (ns, utc)
        elif kind == 'rest_response':
            require(requested and received is None and row['status'] == 200, 'invalid REST response')
            received = (ns, utc)
            seed, book = snapshot(row['raw'])
            require(seed == row['lastUpdateId'], 'REST journal ID mismatch')
        elif kind == 'ws_close':
            require(received and row['reason'] == 'duration_elapsed', 'incomplete WS window')
            closed = (ns, utc)
        else:
            raise ValueError(f'unknown journal record {kind!r}')
    require(closed and frames and seed, 'missing complete WS / REST evidence')
    bridge = next((u for u in frames if u > seed or (not strict_post_seed and u == seed)), None)
    require(bridge is not None, 'no WS bridge to REST')
    start, prev, _, _, _ = frames[bridge]
    require((prev == seed or prev < seed and start <= seed) if strict_post_seed else start <= seed,
            'first eligible frame cannot bridge REST')
    return dict(path=path, frames=frames, seed=seed, book=book, bridge=bridge, first_u=first_u,
                last_u=last_u, opened=opened, closed=closed, requested=requested, received=received,
                max_idle_ns=max_idle_ns)


def apply(book, changes):
    for side, updates in zip(book, changes):
        for price, qty in updates.items():
            if qty == 0:
                side.pop(price, None)
            else:
                side[price] = qty
    require(sum(map(len, book)) <= MAX_LEVELS, 'book exceeds level limit')


@dataclass(frozen=True)
class State:
    u: int
    ns: int
    top: dict
    covered: bool


def state(u, ns, book, bounds):
    bids = nlargest(10, book[0])
    asks = nsmallest(10, book[1])
    covered = (len(bids) == len(asks) == 10 and bids[-1] >= bounds[0]
               and asks[-1] <= bounds[1] and bids[0] < asks[0])
    return State(u, ns, {k: [(str(p), str(side[p])) for p in prices]
                         for k, side, prices in zip(('bids', 'asks'), book, (bids, asks))}, covered)


def bounds(wire):
    return min(wire['book'][0]), max(wire['book'][1])


def replay_wire(path, *, strict_post_seed, inspected=None, check=lambda: None):
    raw = inspected or inspect_wire(path, strict_post_seed=strict_post_seed)
    book = tuple(side.copy() for side in raw['book'])
    boundary = bounds(raw)
    for row in rows(path):
        check()
        if row['kind'] == 'ws_message' and row['u'] >= raw['bridge']:
            value, updates = ws_update(row['raw'])
            u = value['u']
            apply(book, updates)
            yield state(u, raw['frames'][u][3], book, boundary)


def parquet_rows(base, kind):
    import pyarrow.parquet as pq

    paths = sorted((base / kind).glob('*/*.parquet'))
    require(0 < len(paths) <= MAX_SHARDS, f'invalid {kind} shard count')
    count = 0
    levels = ['bid_prices', 'bid_qtys', 'ask_prices', 'ask_qtys']
    columns = (['timestamp', 'U', 'u', 'pu', *levels] if kind == 'diff'
               else ['timestamp', *levels, 'last_u'])
    for path in paths:
        f = pq.ParquetFile(path)
        require(f.schema_arrow.names == columns, f'unexpected {kind} Parquet schema')
        for batch in f.iter_batches(batch_size=8, use_threads=False):
            for row in batch.to_pylist():
                count += 1
                require(count <= MAX_FRAMES, f'excess {kind} rows')
                yield row


def parquet_book(row, *, checkpoint):
    sides = []
    for side in ('bid', 'ask'):
        prices, qtys = row[f'{side}_prices'], row[f'{side}_qtys']
        levels = book_levels(list(zip(prices, qtys, strict=True)), snapshot=checkpoint,
                             limit=MAX_LEVELS if checkpoint else MAX_FRAME_LEVELS, wire=False)
        require(not checkpoint or len(levels) == len(prices), 'duplicate checkpoint level')
        sides.append(levels)
    require(sum(map(len, sides)) <= MAX_LEVELS, 'Parquet row exceeds level limit')
    return tuple(sides)


def replay_parquet(base, raw, audit, *, check=lambda: None):
    checkpoints = iter(parquet_rows(base, 'checkpoint'))
    seed = next(checkpoints, None)
    bridge = raw['bridge']
    frames = raw['frames']
    require(seed and (seed['last_u'], seed['timestamp']) == (bridge, frames[bridge][2]),
            'missing persisted post-bridge checkpoint')
    book = parquet_book(seed, checkpoint=True)
    boundary = bounds(raw)
    audit.update(diffs=0, checkpoints=1)
    yield state(bridge, frames[bridge][3], book, boundary)
    checkpoint = next(checkpoints, None)
    diffs = iter(parquet_rows(base, 'diff'))
    prev = bridge
    for u, (start, pu, ts, ns, _) in frames.items():
        check()
        if u <= bridge:
            continue
        diff = next(diffs, None)
        require(diff and (diff['U'], diff['u'], diff['pu'], diff['timestamp']) == (start, u, prev, ts)
                and pu == prev, f'missing or discontinuous persisted diff at u={u}')
        audit['diffs'] += 1
        apply(book, parquet_book(diff, checkpoint=False))
        if checkpoint:
            target = checkpoint['last_u']
            require(target >= u, f'checkpoint at unwitnessed or duplicate u={target}')
            if target == u:
                require(checkpoint['timestamp'] == ts, f'checkpoint timestamp differs at u={u}')
                expected = parquet_book(checkpoint, checkpoint=True)
                audit['checkpoint_checks'] += 1
                audit['checkpoints'] += 1
                if expected != book:
                    audit['checkpoint_mismatches'] += 1
                    if len(audit['checkpoint_details']) < MAX_DETAILS:
                        details = {}
                        for name, a, b in zip(('bids', 'asks'), book, expected):
                            # First differing full-book price per side, not just top 10.
                            price = next((p for p in sorted(a.keys() | b.keys()) if a.get(p) != b.get(p)), None)
                            if price is not None:
                                details[name] = dict(price=str(price), replayed=str(a[price]) if price in a else None,
                                                     persisted=str(b[price]) if price in b else None)
                        audit['checkpoint_details'].append(dict(u=u, timestamp=ts, seed_u=bridge, **details))
                # Never replace the replayed state with a later checkpoint.
                checkpoint = next(checkpoints, None)
        prev = u
        yield state(u, ns, book, boundary)
    require(checkpoint is None and next(diffs, None) is None, 'unpaired Parquet rows at end of segment')


def compare(rtb, witness, start, end):
    counts = dict(shared=0, matched=0, mismatches=0, insufficient_depth=0,
                  rtb_only=0, witness_only=0, details=[], matched_span_seconds=0.0,
                  interior_missing_final_ids=0, first_shared_u=None, last_shared_u=None)
    first_match = last_match = None
    pending_misses = 0
    # Exhaust both sources even outside the overlap: the Parquet tail still needs auditing.
    a, b = (iter(s for s in source if start <= s.ns <= end) for source in (rtb, witness))
    left, right = next(a, None), next(b, None)
    while left is not None or right is not None:
        if right is None or left is not None and left.u < right.u:
            counts['rtb_only'] += 1
            pending_misses += 1
            left = next(a, None)
        elif left is None or right.u < left.u:
            counts['witness_only'] += 1
            pending_misses += 1
            right = next(b, None)
        else:
            if counts['shared']:
                counts['interior_missing_final_ids'] += pending_misses
            else:
                counts['first_shared_u'] = left.u
            pending_misses = 0
            counts['last_shared_u'] = left.u
            counts['shared'] += 1
            if not (left.covered and right.covered):
                counts['insufficient_depth'] += 1
            elif all([(Decimal(p), Decimal(q)) for p, q in left.top[k]] ==
                     [(Decimal(p), Decimal(q)) for p, q in right.top[k]] for k in left.top):
                counts['matched'] += 1
                first_match = first_match if first_match is not None else max(left.ns, right.ns)
                last_match = min(left.ns, right.ns)
            else:
                counts['mismatches'] += 1
                if len(counts['details']) < MAX_DETAILS:
                    counts['details'].append(dict(u=left.u, rtb=left.top, witness=right.top,
                                                  rtb_ns=left.ns, witness_ns=right.ns))
            left, right = next(a, None), next(b, None)
    if first_match is not None:
        counts['matched_span_seconds'] = max(0, last_match - first_match) / NS
    return counts


class WireWriter:
    def __init__(self, path, file):
        self.path, self.file, self.size = path, file, 0
        self.hash = sha256()

    def write(self, kind, *, stamp=None, **fields):
        ns, utc = stamp if stamp is not None else (time.monotonic_ns(), time.time_ns())
        row = dict(kind=kind, connection=1, utc_ns=utc, monotonic_ns=ns, **fields)
        line = (json.dumps(row, separators=(',', ':'), ensure_ascii=True) + '\n').encode('ascii')
        require(len(line) <= MAX_LINE and self.size + len(line) <= MAX_BYTES, 'RTB journal exceeds limit')
        disk_guard(self.path.parent, len(line))
        require(self.file.write(line) == len(line), 'short RTB journal write')
        self.hash.update(line)
        self.size += len(line)
        return row['monotonic_ns']


def ws_connect():
    from websockets.asyncio.client import connect

    class Direct(connect):
        def process_redirect(self, exc):
            return exc  # No redirects or alternate endpoints.

    return Direct(WS_URL, proxy=None, open_timeout=5, close_timeout=2, compression=None,
                  max_size=MAX_MESSAGE, max_queue=8)


async def rest_seed(journal):
    import httpx

    journal.write('rest_request', url=REST_URL)
    async with asyncio.timeout(5):
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            async with client.stream('GET', REST_URL, headers={'Accept-Encoding': 'identity'}) as response:
                require(response.status_code == 200 and
                        response.headers.get('content-encoding', 'identity').lower() == 'identity',
                        f'unexpected RTB REST status or encoding: {response.status_code}')
                body = bytearray()
                async for chunk in response.aiter_raw():
                    require(len(body) + len(chunk) <= MAX_MESSAGE, 'RTB REST body too large')
                    body.extend(chunk)
    raw = body.decode('utf-8')
    last_u, book = snapshot(raw)
    journal.write('rest_response', raw=raw, lastUpdateId=last_u, status=200)
    # Float inputs to the actual RTB alignment/DOM, as in Data's REST adapter.
    return last_u, *({float(p): float(q) for p, q in side.items()} for side in book)


async def capture_rtb(root, journal):
    from backend.binance.stream_parser import parse_depth
    from backend.engine.depth_alignment import DepthAlignment
    from backend.engine.dom import DOMProcessor
    from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder

    class StrictRecorder(DepthL2RawRecorder):
        flush_error = None

        async def _flush_async(self, *, raise_on_error=False):
            # Latch even a background failure that recorder.stop() would only log.
            if self.flush_error is not None:
                raise self.flush_error
            try:
                disk_guard(root, MAX_BYTES)
                await super()._flush_async(raise_on_error=True)
            except Exception as exc:
                self.flush_error = exc
                raise

    recorder = StrictRecorder(data_dir=str(root / 'rtb'), level_cap=0, buffer_size=256)
    dom = DOMProcessor()
    rtb_bridge = last_applied = 0
    aligned_at = None

    def publish(depth, seed):
        nonlocal rtb_bridge, last_applied, aligned_at
        if seed:
            require(not rtb_bridge, 'unexpected RTB reseed')
            rtb_bridge = depth['final_update_id']
            aligned_at = [time.monotonic_ns(), time.time_ns()]
        checkpoint = dom.copy_book_raw() if seed or recorder.checkpoint_due(depth['timestamp']) else None
        recorder.on_depth(depth, checkpoint, aligned=True, seed=seed)
        last_applied = depth['final_update_id']

    alignment = DepthAlignment(dom, publish, buffer_limit=128, level_limit=MAX_LEVELS)
    disk_guard(root, MAX_BYTES)
    require(await recorder.start(), 'isolated recorder refused to start')
    loop = asyncio.get_running_loop()
    seed_task = None
    count = last = last_ts = 0
    try:
        async with ws_connect() as stream:
            journal.write('ws_open', url=WS_URL)
            deadline = loop.time() + SECONDS
            idle = loop.time() + 5
            ticket = None
            snapshot_u = None
            while True:
                cutoff = min(deadline, idle)
                require(loop.time() < cutoff, 'RTB processing exceeded capture deadline')
                timer = asyncio.timeout_at(cutoff)
                try:
                    async with timer:
                        message = await stream.recv()
                except TimeoutError:
                    if not timer.expired():
                        raise
                    require(deadline < idle, 'RTB WS idle timeout')
                    break
                received = loop.time()
                stamp = (time.monotonic_ns(), time.time_ns())
                require(received < cutoff and isinstance(message, str), 'late or non-text RTB depth frame')
                idle = received + 5
                value, _ = ws_update(message)
                u = value['u']
                count += 1
                require(count <= MAX_FRAMES and u > last and (not last or value['pu'] == last)
                        and value['T'] >= last_ts, f'RTB sequence broke or frame limit at u={u}')
                last, last_ts = u, value['T']
                journal.write('ws_message', stamp=stamp, raw=message,
                              **{k: value[k] for k in ('U', 'u', 'pu', 'E', 'T')})
                frame = parse_depth(value)
                frame['source_generation'] = 1
                alignment.on_depth(frame)
                if count == 1:
                    ticket = alignment.request_ticket
                    require(ticket is not None, 'RTB alignment did not request a REST seed')
                    seed_task = asyncio.create_task(rest_seed(journal))
                if snapshot_u is None and seed_task.done():
                    candidate = seed_task.result()
                    snapshot_u = candidate[0]
                    require(loop.time() < deadline and alignment.request_ticket == ticket,
                            'RTB REST completed after deadline or alignment ticket expired')
                    alignment.complete(ticket, candidate)
                if snapshot_u is not None and (rtb_bridge or u >= snapshot_u):
                    require(dom.is_book_valid() and last_applied == u, f'RTB did not align/apply u={u}')
                if recorder.flush_error is not None:
                    raise recorder.flush_error
                await asyncio.sleep(0)
        journal.write('ws_close', reason='duration_elapsed')
        require(count and rtb_bridge and last_applied == last and snapshot_u, 'RTB missing aligned window')
    finally:
        if seed_task is not None:
            if not seed_task.done():
                seed_task.cancel()
            await asyncio.gather(seed_task, return_exceptions=True)
        result = await recorder.stop()
        status = recorder.get_status()
        if recorder.flush_error is not None:
            raise recorder.flush_error
        require(result['status'] == 'stopped' and not any(status[k] for k in (
            'dropped_diff_count', 'dropped_checkpoint_count', 'tap_error_count', 'dirty_buffer',
            'writer_lock', 'last_size_cap_error')), f'isolated recorder did not stop cleanly: {result}')
    disk_guard(root)
    return dict(bridge=rtb_bridge, snapshot=snapshot_u, last_u=last, ws_messages=count,
                aligned_at=aligned_at, diffs=result['session_diffs'], checkpoints=result['session_checkpoints'])


def json_exclusive(path, value):
    data = (json.dumps(value, sort_keys=True, indent=2) + '\n').encode('utf-8')
    disk_guard(path.parent, len(data))
    with path.open('xb') as f:
        require(f.write(data) == len(data), 'short JSON write')
        f.flush()
        os.fsync(f.fileno())


def session_path(path):
    requested = Path(path)
    parent = Path('D:/Temp')
    require(os.name == 'nt' and requested.is_absolute() and requested.parent == parent
            and re.fullmatch(r'rtb-l2-[A-Za-z0-9][A-Za-z0-9_-]{0,47}', requested.name),
            'session must be D:/Temp/rtb-l2-<unique>')
    require(parent.resolve(strict=True) == parent and
            not any((p / '.git').exists() for p in (parent, *parent.parents)),
            'D:/Temp must be a real directory outside Git')
    return requested


def _rtb_child(path):
    root = session_path(path)
    require(root.resolve(strict=True) == root and Path(os.environ['TEMP']) == root,
            'RTB child must use its isolated session as TEMP')
    require(not (root / 'rtb.json').exists(), 'RTB output already exists')
    (root / 'rtb').mkdir()
    journal = root / 'rtb-wire.jsonl'
    with journal.open('xb', buffering=0) as f:
        writer = WireWriter(journal, f)
        info = asyncio.run(capture_rtb(root, writer))
        os.fsync(f.fileno())
    require(digest(journal) == dict(bytes=writer.size, sha256=writer.hash.hexdigest()),
            'persisted RTB journal differs from writes')
    json_exclusive(root / 'rtb.json', info)


def run_pair(root):
    # Do not inherit settings, credentials, proxy/CA overrides, PATH, or dotenv controls.
    env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR') if k in os.environ}
    env.update(TEMP=str(root), TMP=str(root), TMPDIR=str(root))
    children = []
    deadline = time.monotonic() + 645
    try:
        for name, args in (
            ('rtb', ['-c', 'from scripts.compare_l2_live_isolated import _rtb_child; '
                     'import sys; _rtb_child(sys.argv[1])', str(root)]),
            ('witness', [str(WITNESS), '--capture-live', '--name', 'witness', '--seconds', str(SECONDS)]),
        ):
            log = root / f'{name}.log'
            with log.open('xb') as out:
                children.append((name, subprocess.Popen([sys.executable, '-B', *args], cwd=ROOT, env=env,
                                                        stdin=subprocess.DEVNULL, stdout=out, stderr=out)))
        while True:
            statuses = {name: p.poll() for name, p in children}
            bad = {name: code for name, code in statuses.items() if code not in (0, None)}
            require(not bad, f'capture subprocess failed: {bad}; inspect session logs')
            if all(code == 0 for code in statuses.values()):
                return
            require(time.monotonic() < deadline, 'capture subprocess deadline exceeded')
            time.sleep(0.1)
    finally:
        for _, proc in children:
            if proc.poll() is None:
                proc.kill()
        for _, proc in children:
            proc.wait(timeout=5)


BASE = Path('rtb/btcusdt/depth_l2_raw')
REQUIRED = ('rtb-wire.jsonl', 'rtb.json', 'witness/capture.jsonl', 'witness/manifest.json')
SOURCES = ('scripts/compare_l2_live_isolated.py', 'scripts/capture_l2_witness.py',
           'backend/binance/stream_parser.py', 'backend/engine/depth_alignment.py',
           'backend/engine/dom.py', 'backend/recorder/depth_l2_raw_recorder.py')


def artifacts(root):
    # Require the expected per-day Parquet layout; never follow reparse points.
    filenames = set(REQUIRED)
    for kind in ('diff', 'checkpoint'):
        directory = root / BASE / kind
        safe_local(root, directory)
        count = 0
        for day in directory.iterdir():
            safe_local(root, day)
            require(re.fullmatch(r'\d{4}-\d{2}-\d{2}', day.name) and day.is_dir(), 'unexpected Parquet day path')
            for path in day.iterdir():
                safe_local(root, path)
                count += 1
                require(count <= MAX_SHARDS and path.is_file() and path.suffix == '.parquet',
                        f'invalid {kind} shard inventory')
                filenames.add(path.relative_to(root).as_posix())
        require(count > 0, f'no {kind} shards')
    result = {}
    parquet_bytes = 0
    for name in sorted(filenames):
        path = root / name
        safe_local(root, path)
        if name.endswith('.parquet'):
            parquet_bytes += path.stat().st_size
            require(parquet_bytes <= MAX_BYTES, 'aggregate Parquet size exceeds verification limit')
        result[name] = digest(path, MAX_BYTES if not name.endswith('.json') else 1 << 20)
    return result


def safe_local(root, path):
    for part in (path, *path.parents):
        s = part.lstat()
        require(not stat.S_ISLNK(s.st_mode)
                and not getattr(s, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                f'reparse point or symlink: {part}')
        if part == root:
            return
    raise ValueError(f'not under session root: {path}')


def load_metadata(path, cap=1 << 20):
    with path.open('rb') as f:
        data = f.read(cap + 1)
    require(len(data) <= cap, f'metadata too large: {path.name}')
    return load_json(data)


def report_alignment(wire):
    bridge = wire['bridge']
    start, prev, ts, ns, utc = wire['frames'][bridge]
    return dict(snapshot_last_update_id=wire['seed'], ws_messages=len(wire['frames']),
                first_u=wire['first_u'], last_u=wire['last_u'],
                bridge=dict(U=start, u=bridge, pu=prev, exchange_timestamp_ms=ts,
                            monotonic_ns=ns, utc_ns=utc),
                rest_request=wire['requested'], rest_response=wire['received'],
                ws_open=wire['opened'], ws_close=wire['closed'], segments=1)


def recheck(root):
    deadline = time.monotonic() + RECHECK_SECONDS

    def check():
        require(time.monotonic() < deadline, 'offline verification deadline exceeded')

    seal = load_metadata(root / 'seal.json')
    files = artifacts(root)
    require(seal['schema'] == 1 and files == seal['artifacts']
            and seal['sources']['scripts/capture_l2_witness.py']['sha256'] == WITNESS_HASH,
            'artifact hash/inventory or source pin mismatch')
    a = inspect_wire(root / 'rtb-wire.jsonl', strict_post_seed=False, check=check)
    b = inspect_wire(root / 'witness/capture.jsonl', strict_post_seed=True, check=check)
    rtb_meta = load_metadata(root / 'rtb.json')
    witness_meta = load_metadata(root / 'witness/manifest.json')
    require(all(witness_meta[k] == v for k, v in dict(schema=1, status='complete', symbol='BTCUSDT',
                requested_seconds=SECONDS, ws_url=WS_URL, rest_url=REST_URL, last_u=b['last_u'],
                snapshot_last_update_id=b['seed'], bridge_final_u=b['bridge'], ws_messages=len(b['frames']),
                file=dict(path='capture.jsonl', **files['witness/capture.jsonl'])).items()),
            'witness manifest disagrees with raw capture')
    require(all(rtb_meta[k] == v for k, v in dict(snapshot=a['seed'], bridge=a['bridge'],
                last_u=a['last_u'], ws_messages=len(a['frames'])).items()), 'RTB metadata disagrees with raw capture')
    require(all(SECONDS * NS <= x['closed'][0] - x['opened'][0] <= (SECONDS + 5) * NS
                and x['received'][0] - x['requested'][0] <= 5 * NS
                and x['max_idle_ns'] <= 5 * NS
                and x['closed'][0] - x['frames'][x['last_u']][3] <= 8 * NS for x in (a, b)),
            'a capture window or REST duration disagrees with declared limits')
    aligned_ns, aligned_utc = rtb_meta['aligned_at']
    require(max(a['received'][0], a['frames'][a['bridge']][3]) <= aligned_ns <= a['closed'][0]
            and positive(aligned_utc), 'invalid RTB post-bridge publication time')
    first = max(aligned_ns, b['received'][0], b['frames'][b['bridge']][3])
    last = min(x['frames'][x['last_u']][3] for x in (a, b))
    overlap = max(0, last-first) / NS
    audit = dict(checkpoint_checks=0, checkpoint_mismatches=0, checkpoint_details=[])
    compared = compare(replay_parquet(root / BASE, a, audit, check=check),
                       replay_wire(b['path'], strict_post_seed=True, inspected=b, check=check), first, last)
    require(all(audit[k] == rtb_meta[k] for k in ('diffs', 'checkpoints')), 'Parquet counts disagree with recorder')
    require(artifacts(root) == files, 'artifacts changed during offline verification')
    check()
    failures = []
    for failed, reason in (
        (overlap < MIN_OVERLAP, 'insufficient aligned overlap'),
        (not compared['matched'], 'no exact covered top-10 matches'),
        (compared['matched_span_seconds'] < MIN_OVERLAP, 'insufficient time span between exact covered matches'),
        (compared['interior_missing_final_ids'], 'missing exact final IDs between first and last shared IDs'),
        (compared['mismatches'], 'top-10 mismatch'),
        (compared['insufficient_depth'], 'shared IDs without verifiable top 10'),
        (not audit['checkpoint_checks'], 'no within-segment checkpoint checks'),
        (audit['checkpoint_mismatches'], 'persisted checkpoint mismatch'),
    ):
        if failed:
            failures.append(reason)
    return dict(status='fail' if failures else 'pass', failures=failures, requested_seconds=SECONDS,
                ws_overlap_seconds=max(0, min(a['closed'][0], b['closed'][0]) -
                                      max(a['opened'][0], b['opened'][0])) / NS,
                aligned_overlap_seconds=overlap, aligned_overlap_monotonic_ns=[first, last],
                rtb=dict(**report_alignment(a), aligned_at=rtb_meta['aligned_at']),
                witness=report_alignment(b), comparison=compared, parquet=audit,
                artifacts=files, source_hashes=seal['sources'],
                limits=dict(min_overlap_seconds=MIN_OVERLAP, top_levels=10, rest_depth=1000,
                            max_book_levels=MAX_LEVELS, max_frames=MAX_FRAMES, max_payload=MAX_MESSAGE,
                            max_journal_bytes=MAX_BYTES, detail_cap=MAX_DETAILS, disk_floor_bytes=MIN_FREE,
                            recheck_seconds=RECHECK_SECONDS),
                historical_s6='unchanged; no historical approval')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest='command')
    live = commands.add_parser('live', allow_abbrev=False, help='one opted-in public session')
    live.add_argument('--capture-live', action='store_true', help='required; parent only')
    live.add_argument('--session', required=True, action='append', help='new D:/Temp/rtb-l2-<unique> directory')
    offline = commands.add_parser('recheck', allow_abbrev=False, help='read sealed session; no network or writes')
    offline.add_argument('--session', required=True, action='append', help='existing sealed session')
    args = parser.parse_args(argv)
    if args.command is None:
        parser.error('a subcommand is required')
    if args.command == 'live' and not args.capture_live:
        parser.error('--capture-live is required')
    if len(args.session) != 1:
        parser.error('--session must be provided exactly once')
    try:
        root = session_path(args.session[0])
        if args.command == 'live':
            sources = {p: digest(ROOT / p) for p in SOURCES}
            require(sources['scripts/capture_l2_witness.py']['sha256'] == WITNESS_HASH, 'T7 witness hash differs')
            disk_guard(root.parent, 3 * MAX_BYTES)
            root.mkdir(mode=0o700)
            run_pair(root)
            require(all(digest(ROOT / p) == info for p, info in sources.items()), 'capture sources changed')
            json_exclusive(root / 'seal.json', dict(schema=1, sources=sources, artifacts=artifacts(root)))
        safe_local(root, root / 'seal.json')
        report = recheck(root)
        if args.command == 'live':
            json_exclusive(root / 'report.json', report)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report['status'] == 'pass' else 1
    except (Exception, KeyboardInterrupt) as exc:
        print(f'Comparison incomplete: {type(exc).__name__}: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

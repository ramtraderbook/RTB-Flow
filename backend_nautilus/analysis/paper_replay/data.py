"""Assemble a private Replay data directory cut to one session span.

Reads Data-program `aggTrades_tape` segments (checking aggregate-trade-id
continuity), writes cut `aggTrades/{date}.parquet` files, and creates Windows
directory junctions (or POSIX symlinks) for the read-only L2 depth directories
so the source `data/` tree is never written.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

_SEG_RE = re.compile(r"^seg-(\d+)-(\d+)\.parquet$")


def _date_strings(start_ms: int, end_ms: int) -> list[str]:
    if end_ms <= start_ms:
        raise ValueError("end_ms must be > start_ms")
    dt = datetime.fromtimestamp(start_ms / 1000.0, tz=timezone.utc).date()
    end_dt = datetime.fromtimestamp((end_ms - 1) / 1000.0, tz=timezone.utc).date()
    out = []
    while dt <= end_dt:
        out.append(dt.isoformat())
        dt += timedelta(days=1)
    return out


def _link_directory(link_path: Path, target: Path) -> str:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(link_path):
        if os.path.realpath(link_path) == os.path.realpath(target):
            return "existing"
        raise FileExistsError(f"link path exists with another target: {link_path}")
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise OSError(f"mklink /J failed ({proc.returncode}): {proc.stdout} {proc.stderr}")
        return "junction"
    os.symlink(target, link_path, target_is_directory=True)
    return "symlink"


def scan_agg_trades_tape(tape_date_dir: str | Path) -> dict:
    """Validate aggregate-trade-id continuity for every segment of one UTC day."""
    tape_date_dir = Path(tape_date_dir)
    files = sorted(tape_date_dir.glob("seg-*.parquet"))
    if not files:
        raise FileNotFoundError(f"no aggTrades_tape segments in {tape_date_dir}")
    parsed = []
    for path in files:
        m = _SEG_RE.match(path.name)
        if not m:
            raise ValueError(f"unexpected aggTrades_tape segment name: {path.name}")
        first_id, last_id = int(m.group(1)), int(m.group(2))
        parsed.append((first_id, last_id, path))
    parsed.sort(key=lambda x: x[0])
    prev_last = None
    total_rows = 0
    for first_id, last_id, path in parsed:
        table = pq.read_table(path, columns=["agg_trade_id", "timestamp"])
        ids = table.column("agg_trade_id").to_pylist()
        ts = table.column("timestamp").to_pylist()
        if not ids:
            raise ValueError(f"empty aggTrades segment: {path.name}")
        if ids[0] != first_id or ids[-1] != last_id:
            raise ValueError(
                f"segment {path.name} id range mismatch: rows={ids[0]}..{ids[-1]}"
            )
        for i in range(len(ids) - 1):
            if ids[i + 1] != ids[i] + 1:
                raise ValueError(
                    f"aggTrade id gap inside {path.name}: {ids[i]} -> {ids[i + 1]}"
                )
            if ts[i + 1] < ts[i]:
                raise ValueError(
                    f"aggTrade timestamp decrease inside {path.name}: {ts[i]} -> {ts[i + 1]}"
                )
        if prev_last is not None and ids[0] != prev_last + 1:
            raise ValueError(
                f"aggTrade id discontinuity between segments: {prev_last} -> {ids[0]} "
                f"({path.name})"
            )
        prev_last = ids[-1]
        total_rows += len(ids)
    return {
        "date_dir": str(tape_date_dir),
        "segments": len(parsed),
        "rows": total_rows,
        "first_id": parsed[0][0] if parsed else None,
        "last_id": prev_last,
        "gaps": 0,
    }


def assemble_replay_data(
    source_data_dir: str | Path,
    replay_data_dir: str | Path,
    *,
    symbol: str = "btcusdt",
    start_ms: int,
    end_ms: int,
    link_dirs: tuple[str, ...] = ("depth_l2_raw", "depth_snapshots"),
    overwrite: bool = False,
) -> dict:
    """Assemble private replay data for [start_ms, end_ms) from source tapes."""
    source_data_dir = Path(source_data_dir)
    replay_data_dir = Path(replay_data_dir)
    if replay_data_dir.exists() and any(replay_data_dir.iterdir()) and not overwrite:
        raise FileExistsError(f"replay data directory is not empty: {replay_data_dir}")
    dates = _date_strings(start_ms, end_ms)
    symbol_lc = symbol.lower()
    tape_root = source_data_dir / symbol_lc / "aggTrades_tape"
    out_agg_dir = replay_data_dir / symbol_lc / "aggTrades"
    out_agg_dir.mkdir(parents=True, exist_ok=True)

    continuity: dict[str, dict] = {}
    global_prev_last = None
    all_filtered: dict[str, list[pa.Table]] = {d: [] for d in dates}
    for date_str in dates:
        day_audit = scan_agg_trades_tape(tape_root / date_str)
        if global_prev_last is not None and day_audit["first_id"] != global_prev_last + 1:
            raise ValueError(
                "aggTrade id discontinuity across UTC days: "
                f"{global_prev_last} -> {day_audit['first_id']} on {date_str}"
            )
        global_prev_last = day_audit["last_id"]
        # Second pass: stream full columns and keep only rows in the cut span.
        files = sorted((tape_root / date_str).glob("seg-*.parquet"))
        for path in files:
            table = pq.read_table(path)
            if "timestamp" not in table.column_names:
                raise ValueError(f"missing timestamp column in {path}")
            ts = table.column("timestamp")
            mask = pc.and_(pc.greater_equal(ts, pa.scalar(start_ms)), pc.less(ts, pa.scalar(end_ms)))
            filtered = table.filter(mask)
            if filtered.num_rows:
                all_filtered[date_str].append(filtered)
        continuity[date_str] = day_audit

    rows_written: dict[str, int] = {}
    for date_str in dates:
        parts = all_filtered[date_str]
        if parts:
            table = pa.concat_tables(parts)
            # Preserve original segment row order when timestamps are already
            # nondecreasing; otherwise fail closed rather than silently reorder.
            ts_vals = table.column("timestamp").to_pylist()
            if any(ts_vals[i + 1] < ts_vals[i] for i in range(len(ts_vals) - 1)):
                raise ValueError(f"filtered aggTrades for {date_str} are not timestamp-sorted")
            rows_written[date_str] = table.num_rows
        else:
            table = pa.table({
                "agg_trade_id": pa.array([], type=pa.int64()),
                "price": pa.array([], type=pa.float64()),
                "quantity": pa.array([], type=pa.float64()),
                "first_trade_id": pa.array([], type=pa.int64()),
                "last_trade_id": pa.array([], type=pa.int64()),
                "timestamp": pa.array([], type=pa.int64()),
                "is_buyer_maker": pa.array([], type=pa.bool_()),
            })
            rows_written[date_str] = 0
        pq.write_table(table, out_agg_dir / f"{date_str}.parquet")

    links: dict[str, dict] = {}
    for dirname in link_dirs:
        target = source_data_dir / symbol_lc / dirname
        if not target.is_dir():
            links[dirname] = {"status": "missing_source", "target": str(target)}
            continue
        link_path = replay_data_dir / symbol_lc / dirname
        mode = _link_directory(link_path, target)
        links[dirname] = {
            "status": "linked",
            "mode": mode,
            "target": str(target),
            "link_path": str(link_path),
        }

    manifest = {
        "schema_version": "1.0",
        "source_data_dir": str(source_data_dir),
        "replay_data_dir": str(replay_data_dir),
        "symbol": symbol_lc,
        "start_ms": int(start_ms),
        "end_ms": int(end_ms),
        "dates": dates,
        "aggTrades_continuity": continuity,
        "aggTrades_rows_written": rows_written,
        "links": links,
    }
    manifest_path = replay_data_dir / "replay_data_manifest.json"
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2, sort_keys=True)
        fh.write("\n")
    return manifest


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Assemble private Replay data cut to a span.")
    parser.add_argument("--source-data-dir", required=True)
    parser.add_argument("--replay-data-dir", required=True)
    parser.add_argument("--symbol", default="btcusdt")
    parser.add_argument("--start-ms", type=int, required=True)
    parser.add_argument("--end-ms", type=int, required=True)
    parser.add_argument("--no-links", action="store_true")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)
    manifest = assemble_replay_data(
        args.source_data_dir, args.replay_data_dir,
        symbol=args.symbol, start_ms=args.start_ms, end_ms=args.end_ms,
        link_dirs=() if args.no_links else ("depth_l2_raw", "depth_snapshots"),
        overwrite=args.overwrite,
    )
    print(json.dumps(manifest, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

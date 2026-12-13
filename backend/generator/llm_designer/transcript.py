"""Compact, fail-soft storage for per-call LLM transcripts.

Call append_transcript via asyncio.to_thread from asynchronous run code.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import re
import time
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
_MAX_FIELD_BYTES = 64 * 1024
_TRUNCATED = "[truncated]"
_RUN_ID = re.compile(r"[A-Za-z0-9_-]+\Z", re.ASCII)
_append_lock = threading.Lock()
_warned_write_failure = False


def _path(logs_root: str | Path, run_id: str) -> Path:
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid run_id")
    return Path(logs_root) / "llm_transcripts" / f"{run_id}.jsonl.gz"


def _bounded(value: Any) -> Any:
    if isinstance(value, str):
        encoded = value.encode("utf-8")
        if len(encoded) > _MAX_FIELD_BYTES:
            prefix = encoded[:_MAX_FIELD_BYTES - len(_TRUNCATED)]
            return prefix.decode("utf-8", errors="ignore") + _TRUNCATED
        return value
    if isinstance(value, dict):
        return {key: _bounded(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_bounded(item) for item in value]
    return value


def append_transcript(logs_root: str | Path, run_id: str, record: dict) -> None:
    """Append one gzip member; invalid IDs raise, storage failures never do."""
    global _warned_write_failure
    path = _path(logs_root, run_id)
    try:
        line = json.dumps(_bounded(record), ensure_ascii=False, separators=(",", ":")) + "\n"
        with _append_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(path, "at", encoding="utf-8", newline="\n") as stream:
                stream.write(line)
    except Exception:
        with _append_lock:
            if not _warned_write_failure:
                _warned_write_failure = True
                logger.warning("Could not write LLM transcript", exc_info=True)


def prune_transcripts(logs_root: str | Path) -> None:
    """Keep every recent transcript and at least the 200 newest, fail-soft."""
    folder = Path(logs_root) / 'llm_transcripts'
    try:
        root = Path(logs_root)
        if root.exists() and not root.is_dir():
            raise NotADirectoryError(str(root))
        with _append_lock:
            try:
                entries = list(os.scandir(folder))
            except FileNotFoundError:
                return
            files = [(entry.stat(follow_symlinks=False).st_mtime, entry.name, entry.path)
                     for entry in entries if entry.name.endswith('.jsonl.gz') and entry.is_file(follow_symlinks=False)]
            files.sort(key=lambda item: (item[0], item[1]), reverse=True)
            cutoff = time.time() - 90 * 86400
            for modified, _, path in files[200:]:
                if modified < cutoff and os.stat(path, follow_symlinks=False).st_mtime == modified:
                    os.unlink(path)
    except OSError:
        logger.warning('LLM transcript retention failed', exc_info=True)


def read_transcript(logs_root: str | Path, run_id: str, iteration: int | None = None) -> list[dict]:
    """Read all gzip members, optionally selecting one iteration."""
    path = _path(logs_root, run_id)
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        records = [json.loads(line) for line in stream]
    return [record for record in records if iteration is None or record.get("iteration") == iteration]


def variable_messages(messages: list, system_prompt: str, catalog_markers: list[tuple[str, str]]) -> list[dict[str, str]]:
    """Remove system content and marked catalog blocks from normalized messages."""
    result = []
    for message in messages:
        role = message.get("role") if isinstance(message, dict) else message.role
        content = message.get("content", "") if isinstance(message, dict) else message.content
        role = getattr(role, "value", role)
        if role == "system":
            continue
        if system_prompt:
            content = content.replace(system_prompt, "")
        for start, end in catalog_markers:
            while start and start in content:
                first = content.index(start)
                last = content.find(end, first + len(start)) if end else -1
                content = content[:first] + (content[last + len(end):] if last >= 0 else "")
        # HypothesisPlanner builds this JSON on a single line before the next heading.
        content = re.sub(r"(?m)^Allowed catalog: [^\n]*(?:\n|$)", "", content)
        result.append({"role": role, "content": content})
    return result

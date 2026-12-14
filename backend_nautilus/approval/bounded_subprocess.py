"""Callback sync acotado; reutiliza la contención sin conceder ejecución."""
from io import TextIOWrapper
from pathlib import Path
import subprocess
from tempfile import TemporaryFile
from typing import BinaryIO

from .windows_process import WindowsJobProcess, _budget


def _read_text(stream: BinaryIO) -> str:
    """Usa encoding y saltos universales como subprocess.run(text=True)."""
    stream.seek(0)
    with TextIOWrapper(stream) as reader:
        return reader.read()


class BoundedSubprocessRunner:
    """Adaptador Windows para el callback del reproductor semántico."""

    def __init__(self, *, run_timeout_s: float, cleanup_timeout_s: float) -> None:
        self.run_timeout_s = _budget(run_timeout_s, "run_timeout_s")
        self.cleanup_timeout_s = _budget(cleanup_timeout_s, "cleanup_timeout_s")

    def __call__(
        self, args: list[str] | tuple[str, ...], *, cwd: str | Path,
        text: bool, capture_output: bool, check: bool, on_spawn=None,
        on_heartbeat=None, heartbeat_interval_s: float = 20,
    ) -> subprocess.CompletedProcess[str]:
        if text is not True or capture_output is not True or check is not False:
            raise ValueError("bounded runner requires text=True, capture_output=True, check=False")
        if on_heartbeat is not None:
            heartbeat_interval_s = _budget(heartbeat_interval_s, "heartbeat_interval_s")
        # Files avoid pipe-buffer/descendant-EOF waits. Read only after cleanup.
        with TemporaryFile() as stdout, TemporaryFile() as stderr:
            with WindowsJobProcess(
                args, cwd=cwd, run_timeout_s=self.run_timeout_s,
                cleanup_timeout_s=self.cleanup_timeout_s, stdout=stdout, stderr=stderr,
            ) as process:
                if on_spawn is not None:
                    on_spawn(process.pid)
                if on_heartbeat is None:
                    returncode = process.wait()
                else:
                    returncode = process.wait(on_heartbeat=on_heartbeat,
                                              heartbeat_interval_s=heartbeat_interval_s)
            return subprocess.CompletedProcess(
                args, returncode, _read_text(stdout), _read_text(stderr),
            )

"""Opt-in Windows tree containment for the existing JobManager."""
from .windows_process import WindowsJobProcess, _budget


class BoundedJobProcessFactory:
    """Popen-shaped factory; budgets are mandatory and no fallback is allowed."""

    def __init__(self, *, run_timeout_s: float, cleanup_timeout_s: float):
        self.run_timeout_s = _budget(run_timeout_s, "run_timeout_s")
        self.cleanup_timeout_s = _budget(cleanup_timeout_s, "cleanup_timeout_s")

    def __call__(self, args, *, cwd, stdout, stderr, env, creationflags):
        return WindowsJobProcess(
            args, cwd=cwd, stdout=stdout, stderr=stderr, env=env,
            run_timeout_s=self.run_timeout_s, cleanup_timeout_s=self.cleanup_timeout_s,
        )

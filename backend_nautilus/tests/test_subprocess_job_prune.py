"""Tests for `JobManager.prune_jobs` (shared subprocess-worker job store used
by the WFO and Scenario robustness routers).

Scope: only the eviction-candidate filter bug (a `cancelled` job used to be
excluded from pruning, same class of bug fixed in
`test_robustness_api.py::test_prune_jobs_evicts_cancelled_jobs_too` for the
Familia A router's own copy of this logic).
"""
from __future__ import annotations

from backend_nautilus.api._subprocess_job import Job, JobManager


def test_prune_jobs_evicts_cancelled_jobs_too(tmp_path):
    """`cancelled` is a terminal status (set by `JobManager.cancel`) but used
    to be excluded from `prune_jobs`'s eviction-candidate filter (only
    "done"/"error" were considered) — cancelled jobs accumulated without
    bound, defeating `jobs_max_keep`. Must be evicted once the cap is
    exceeded, same as done/error jobs."""
    manager = JobManager(
        job_id_prefix="test",
        results_root=tmp_path,
        logs_dir=tmp_path / "logs",
        scratch_dirname="_test_jobs",
        jobs_max_keep=30,
    )
    scratch_dir = tmp_path / "_test_jobs"
    scratch_dir.mkdir(parents=True)
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()

    jobs = []
    for i in range(manager.jobs_max_keep + 5):
        job = Job(job_id=f"test_cancelled_{i}")
        job.status = "cancelled"
        job.started_at = float(i)
        job.output_path = scratch_dir / f"test_{job.job_id}.json"
        job.log_path = logs_dir / f"test_{job.job_id}.log"
        job.output_path.write_text("{}", encoding="utf-8")
        job.log_path.write_text("log", encoding="utf-8")
        manager.jobs[job.job_id] = job
        jobs.append(job)

    manager.prune_jobs()

    remaining_ids = set(manager.jobs.keys())
    assert len(remaining_ids) == manager.jobs_max_keep

    evicted = [j for j in jobs if j.job_id not in remaining_ids]
    assert len(evicted) == 5
    for job in evicted:
        assert not job.output_path.exists()
        assert not job.log_path.exists()

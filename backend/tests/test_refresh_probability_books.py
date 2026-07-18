"""Batch 5.5 — daily-close refresh orchestrator (`scripts/refresh_probability_books.py`).

Covers the freshness decision (Engram "SPE book freshness: daily-close
refresh, cache+klines two-tier, not cache-dependent"): window/yesterday-
boundary math (B1+B2), the B1-fails -> B2-honest-fallback path (mocked —
NEVER invokes the real cache builder or nautilus), `--dry-run` (no writes,
no subprocess), and idempotence of a full deterministic rebuild.

Pure stdlib + tmp_path + monkeypatch throughout — no real Cribado cache, no
real `.venv-nautilus` subprocess is ever spawned by this test file.
"""
from __future__ import annotations

import json
import subprocess
from datetime import date
from pathlib import Path

import pytest

import scripts.refresh_probability_books as refresh_mod
from backend.probability import book_store
from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.studies import registry as studies_registry
import backend.probability.studies  # noqa: F401 — registers all shipped studies


# ── Window math (yesterday UTC boundary) ────────────────────────────────────


class TestComputeWindow:
    def test_date_to_is_always_yesterday(self) -> None:
        date_from, date_to = refresh_mod.compute_window(
            date(2026, 7, 17), window_days=180, date_from=None
        )
        assert date_to == "2026-07-16"

    def test_default_window_start_is_window_days_back_from_yesterday_inclusive(self) -> None:
        date_from, date_to = refresh_mod.compute_window(
            date(2026, 7, 17), window_days=10, date_from=None
        )
        # yesterday=2026-07-16, 10-day window inclusive -> starts 2026-07-07
        assert date_from == "2026-07-07"
        assert date_to == "2026-07-16"

    def test_explicit_from_override_wins_over_window_days(self) -> None:
        date_from, date_to = refresh_mod.compute_window(
            date(2026, 7, 17), window_days=180, date_from="2026-06-01"
        )
        assert date_from == "2026-06-01"
        assert date_to == "2026-07-16"

    def test_month_boundary_crossing(self) -> None:
        # yesterday of 2026-03-01 is the last day of Feb 2026 (not a leap year)
        date_from, date_to = refresh_mod.compute_window(
            date(2026, 3, 1), window_days=1, date_from=None
        )
        assert date_to == "2026-02-28"
        assert date_from == "2026-02-28"

    def test_rejects_non_positive_window_days(self) -> None:
        with pytest.raises(ValueError):
            refresh_mod.compute_window(date(2026, 7, 17), window_days=0, date_from=None)

    def test_rejects_from_after_yesterday(self) -> None:
        with pytest.raises(ValueError):
            refresh_mod.compute_window(
                date(2026, 7, 17), window_days=180, date_from="2026-07-17"
            )


# ── --studies parsing ────────────────────────────────────────────────────────


class TestParseStudiesArg:
    def test_all_returns_every_registered_study_sorted(self) -> None:
        assert refresh_mod.parse_studies_arg("all") == ["A", "B", "C", "D", "E", "F"]

    def test_all_is_case_insensitive_and_default_on_blank(self) -> None:
        assert refresh_mod.parse_studies_arg("ALL") == studies_registry_ids()
        assert refresh_mod.parse_studies_arg("") == studies_registry_ids()

    def test_single_study(self) -> None:
        assert refresh_mod.parse_studies_arg("B") == ["B"]

    def test_comma_list_stripped_and_uppercased(self) -> None:
        assert refresh_mod.parse_studies_arg("a, c,d") == ["A", "C", "D"]


def studies_registry_ids() -> list[str]:
    return [s.id for s in studies_registry.list_studies()]


# ── B0 klines refresh (Batch 8 NEW DEFAULT primary): success / failure /
# never raises ────────────────────────────────────────────────────────────


class TestRefreshKlines:
    def test_success_returns_ok_true(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, returncode=0, stdout="ok", stderr="")

        monkeypatch.setattr(refresh_mod.subprocess, "run", fake_run)
        ok, msg = refresh_mod.refresh_klines("2026-01-01", "2026-01-02")
        assert ok is True
        assert "OK" in msg

    def test_nonzero_exit_degrades_without_raising(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="boom")

        monkeypatch.setattr(refresh_mod.subprocess, "run", fake_run)
        ok, msg = refresh_mod.refresh_klines("2026-01-01", "2026-01-02")
        assert ok is False
        assert "boom" in msg or "exited 1" in msg

    def test_subprocess_exception_degrades_without_raising(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fake_run(cmd, **kwargs):
            raise OSError("simulated download collision")

        monkeypatch.setattr(refresh_mod.subprocess, "run", fake_run)
        ok, msg = refresh_mod.refresh_klines("2026-01-01", "2026-01-02")
        assert ok is False
        assert "OSError" in msg

    def test_timeout_degrades_without_raising(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fake_run(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=1.0)

        monkeypatch.setattr(refresh_mod.subprocess, "run", fake_run)
        ok, msg = refresh_mod.refresh_klines("2026-01-01", "2026-01-02", timeout_s=1.0)
        assert ok is False
        assert "TimeoutExpired" in msg

    def test_uses_mode_fast_list_form_argv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Guard: the refresh command must be list-form argv (never a shell
        string) and always request the CHEAP `--mode fast` (klines_1m), not
        the ~300 MB/day `precise` (aggTrades) mode."""
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, returncode=0)

        monkeypatch.setattr(refresh_mod.subprocess, "run", fake_run)
        refresh_mod.refresh_klines("2026-01-01", "2026-01-02", symbol="BTCUSDT")
        assert isinstance(captured["cmd"], list)
        assert "--mode" in captured["cmd"]
        assert captured["cmd"][captured["cmd"].index("--mode") + 1] == "fast"


# ── B1 cache extend (OPTIONAL enrichment, --enrich-flow only): success /
# failure / never raises ─────────────────────────────────────────────────────


class TestExtendCache:
    def test_success_returns_ok_true(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, returncode=0, stdout="ok", stderr="")

        monkeypatch.setattr(refresh_mod.subprocess, "run", fake_run)
        ok, msg = refresh_mod.extend_cache("2026-01-01", "2026-01-02")
        assert ok is True
        assert "OK" in msg

    def test_nonzero_exit_degrades_without_raising(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="boom")

        monkeypatch.setattr(refresh_mod.subprocess, "run", fake_run)
        ok, msg = refresh_mod.extend_cache("2026-01-01", "2026-01-02")
        assert ok is False
        assert "boom" in msg or "exited 1" in msg

    def test_subprocess_exception_degrades_without_raising(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Simulates a concurrent-build-style failure (e.g. a locked/partial
        file causing an OSError) — the guard must NEVER propagate this."""

        def fake_run(cmd, **kwargs):
            raise OSError("simulated concurrent cache build collision")

        monkeypatch.setattr(refresh_mod.subprocess, "run", fake_run)
        ok, msg = refresh_mod.extend_cache("2026-01-01", "2026-01-02")
        assert ok is False
        assert "OSError" in msg

    def test_timeout_degrades_without_raising(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fake_run(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=1.0)

        monkeypatch.setattr(refresh_mod.subprocess, "run", fake_run)
        ok, msg = refresh_mod.extend_cache("2026-01-01", "2026-01-02", timeout_s=1.0)
        assert ok is False
        assert "TimeoutExpired" in msg

    def test_never_passes_force_or_deletes_anything(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Guard: the extend command must be read/idempotent — never
        `--force`, never a shell string (list-form argv only)."""
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, returncode=0)

        monkeypatch.setattr(refresh_mod.subprocess, "run", fake_run)
        refresh_mod.extend_cache("2026-01-01", "2026-01-02")
        assert isinstance(captured["cmd"], list)
        assert "--force" not in captured["cmd"]
        assert "--allow-partial" in captured["cmd"]


# ── refresh_study: B1-fails -> B2 honest per-study rebuild path ─────────────


class TestRefreshStudyB2Fallback:
    def test_missing_cache_degrades_to_insufficient_data_never_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With B1 having failed/skipped and NO cache present at all (every
        `_load_day_snapshots` call returns `[]`), Study B must still produce
        a valid (if all-INSUFFICIENT_DATA) book — never raise."""
        from backend.probability import runner as runner_mod

        monkeypatch.setattr(runner_mod, "_load_day_snapshots", lambda *a, **k: [])

        result = refresh_mod.refresh_study(
            "B",
            date_from="2026-01-01",
            date_to="2026-01-03",
            seed=1,
            symbol="btcusdt",
            min_n=50,
            cache_dir=None,
            data_dir=str(tmp_path / "data"),
            books_root=tmp_path / "books",
        )
        assert result.error is None
        assert result.book_id is not None
        assert result.cache_days == 0
        assert result.non_cache_days == 3
        assert result.n_ok_cells == 0  # nothing reached min_n

    def test_study_f_never_probes_cache(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Study F reads klines directly (Decision J proof) — cache
        coverage is not applicable and must be reported as `None`, not a
        fabricated 0."""
        from backend.probability.studies import seasonal

        def fake_klines(date_from, date_to, *, symbol, data_dir):
            return None

        monkeypatch.setattr(seasonal, "load_klines_1m_fn", fake_klines)

        result = refresh_mod.refresh_study(
            "F",
            date_from="2026-01-01",
            date_to="2026-01-03",
            seed=1,
            symbol="btcusdt",
            min_n=50,
            cache_dir=None,
            data_dir=str(tmp_path / "data"),
            books_root=tmp_path / "books",
        )
        assert result.error is None
        assert result.cache_days is None
        assert result.non_cache_days is None


# ── refresh_study writes an immutable book + reports a summary ──────────────


class TestRefreshStudyWritesBook:
    def test_writes_book_and_reports_summary_fields(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.probability import runner as runner_mod

        monkeypatch.setattr(runner_mod, "_load_day_snapshots", lambda *a, **k: [])
        books_root = tmp_path / "books"

        result = refresh_mod.refresh_study(
            "B",
            date_from="2026-01-01",
            date_to="2026-01-02",
            seed=1,
            symbol="btcusdt",
            min_n=50,
            cache_dir=None,
            data_dir=str(tmp_path / "data"),
            books_root=books_root,
        )
        assert result.data_range == "2026-01-01_2026-01-02"
        assert result.built_at == "2026-01-02T23:59:59+00:00"
        assert result.path is not None
        assert Path(result.path).exists()

        loaded = book_store.load_book("B", result.book_id, root=books_root)
        assert loaded is not None
        assert loaded.book_id == result.book_id

    def test_idempotent_rerun_is_a_noop_not_an_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.probability import runner as runner_mod

        monkeypatch.setattr(runner_mod, "_load_day_snapshots", lambda *a, **k: [])
        books_root = tmp_path / "books"
        kwargs = dict(
            date_from="2026-01-01",
            date_to="2026-01-02",
            seed=1,
            symbol="btcusdt",
            min_n=50,
            cache_dir=None,
            data_dir=str(tmp_path / "data"),
            books_root=books_root,
        )

        first = refresh_mod.refresh_study("B", **kwargs)
        second = refresh_mod.refresh_study("B", **kwargs)

        assert first.error is None
        assert second.error is None
        assert first.book_id == second.book_id
        assert first.path == second.path


class TestRefreshStudyRerunAfterNewData:
    """JD Round 2 FIX R2-3 (WARNING): `code_hash` covers code/config/source
    but NOT the underlying DATA — re-running the daily refresh over the
    SAME window after klines/cache were backfilled the SAME UTC day used to
    collide against yesterday's now-stale book with `BookImmutabilityError`,
    crashing the whole multi-study loop before the summary ever printed.

    `book_id` now folds in a data fingerprint (`runner._compute_data_
    fingerprint`), so a legitimate re-run against NEW data produces a
    DISTINCT `book_id` — no collision — AND `refresh_study` never lets a
    per-study exception (of ANY kind, not just `ValueError`) propagate."""

    def test_rerun_with_new_data_yields_a_distinct_book_id_no_immutability_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.probability import runner as runner_mod

        books_root = tmp_path / "books"
        kwargs = dict(
            date_from="2026-01-01", date_to="2026-01-02", seed=1, symbol="btcusdt",
            min_n=1, cache_dir=None, data_dir=str(tmp_path / "data"), books_root=books_root,
            source="cache",
        )

        # First run: NO data available at all -> every mined day missing_data.
        monkeypatch.setattr(runner_mod, "_load_day_snapshots", lambda *a, **k: [])
        first = refresh_mod.refresh_study("B", **kwargs)
        assert first.error is None

        # Simulate a klines/cache backfill landing BETWEEN refreshes: now
        # every day resolves real data.
        def _fake_with_data(date_str, *, symbol, cache_dir):
            day_start = date_str_to_day_start_ms(date_str)
            return [
                (day_start + 5 * 60_000, {
                    "vah_1D": 100.0, "val_1D": 90.0, "vpoc_1D": 95.0,
                    "ohlcv_5m_open": 105.0, "ohlcv_5m_high": 106.0,
                    "ohlcv_5m_low": 104.5, "ohlcv_5m_close": 105.5,
                }),
            ]

        monkeypatch.setattr(runner_mod, "_load_day_snapshots", _fake_with_data)
        second = refresh_mod.refresh_study("B", **kwargs)

        assert second.error is None
        assert second.book_id != first.book_id  # NEW data -> DISTINCT book_id, no collision

        # BOTH books remain independently readable/immutable on disk.
        assert book_store.load_book("B", first.book_id, root=books_root) is not None
        assert book_store.load_book("B", second.book_id, root=books_root) is not None

    def test_book_store_immutability_error_from_save_book_never_aborts_the_loop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Even if `book_store.save_book` DOES raise `BookImmutabilityError`
        (e.g. a genuine same-content-hash collision), `refresh_study` must
        report it as `result.error`, never let it propagate and crash the
        multi-study loop."""
        from backend.probability import runner as runner_mod

        monkeypatch.setattr(runner_mod, "_load_day_snapshots", lambda *a, **k: [])

        def _boom(book, root):
            raise book_store.BookImmutabilityError("simulated data-fingerprint collision")

        # `refresh_study` does `from backend.probability import book_store`
        # LOCALLY (module-cache lookup) — patching the SAME cached module
        # object via this file's own top-level `book_store` import affects
        # that local lookup too (same object identity, `sys.modules`).
        monkeypatch.setattr(book_store, "save_book", _boom)

        result = refresh_mod.refresh_study(
            "B",
            date_from="2026-01-01", date_to="2026-01-02", seed=1, symbol="btcusdt",
            min_n=1, cache_dir=None, data_dir=str(tmp_path / "data"),
            books_root=tmp_path / "books", source="cache",
        )
        assert result.error is not None
        assert "BookImmutabilityError" in result.error


# ── --dry-run: no subprocess, no writes ──────────────────────────────────────


class TestMainDryRun:
    def test_dry_run_never_calls_subprocess_or_writes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        def boom_run(cmd, **kwargs):
            raise AssertionError("dry-run must never spawn a subprocess")

        monkeypatch.setattr(refresh_mod.subprocess, "run", boom_run)

        def boom_build_book(*a, **k):
            raise AssertionError("dry-run must never build a book")

        monkeypatch.setattr(refresh_mod, "refresh_study", lambda *a, **k: boom_build_book())

        rc = refresh_mod.main(
            [
                "--dry-run",
                "--studies", "B",
                "--window-days", "5",
            ]
        )
        assert rc == 0

        captured = capsys.readouterr()
        payload = json.loads(captured.out)
        assert payload["dry_run"] is True
        assert payload["studies"] == ["B"]
        # Batch 8 pivot: klines is the default primary spine, refreshed by
        # default; cache-flow enrichment is opt-in (off by default).
        assert payload["source"] == "klines"
        assert payload["klines_refresh_planned"] is True
        assert payload["enrich_flow_planned"] is False

    def test_no_klines_refresh_flag_is_reflected_in_dry_run_plan(
        self, capsys: pytest.CaptureFixture
    ) -> None:
        rc = refresh_mod.main(["--dry-run", "--studies", "B", "--no-klines-refresh"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["klines_refresh_planned"] is False

    def test_enrich_flow_flag_is_reflected_in_dry_run_plan(
        self, capsys: pytest.CaptureFixture
    ) -> None:
        rc = refresh_mod.main(["--dry-run", "--studies", "B", "--enrich-flow"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["enrich_flow_planned"] is True
        assert payload["source"] == "klines+flow"


# ── main(): B1 fails -> still builds books (B2) -> exit code reflects errors ─


class TestMainEndToEnd:
    def test_b0_klines_refresh_failure_does_not_abort_the_refresh(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        """Batch 8: B0 (klines refresh, the new default primary step)
        failing must never abort the refresh — same never-fatal guard the
        old B1 cache-extend test exercised, just against the new default
        step. `--enrich-flow` is NOT passed here, so B1 (cache extend) is
        never attempted at all (opt-in only, Batch 8)."""
        from backend.probability import runner as runner_mod

        monkeypatch.setattr(runner_mod, "_load_day_snapshots", lambda *a, **k: [])

        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="race")

        monkeypatch.setattr(refresh_mod.subprocess, "run", fake_run)

        books_root = tmp_path / "books"
        rc = refresh_mod.main(
            [
                "--studies", "B",
                "--window-days", "2",
                "--books-root", str(books_root),
                "--data-dir", str(tmp_path / "data"),
            ]
        )
        assert rc == 0  # B0 degrading is NOT a fatal error
        payload = json.loads(capsys.readouterr().out)
        assert payload["source"] == "klines"
        assert payload["klines_refresh"]["attempted"] is True
        assert payload["klines_refresh"]["ok"] is False
        assert payload["cache_extend"]["attempted"] is False  # opt-in only, not requested
        assert payload["studies"][0]["study_id"] == "B"
        assert payload["studies"][0]["error"] is None
        assert Path(payload["studies"][0]["path"]).exists()

    def test_enrich_flow_also_attempts_b1_cache_extend_and_degrades_honestly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        """`--enrich-flow` attempts BOTH B0 (klines refresh) and B1 (cache
        extend); either failing is still non-fatal, and studies mine with
        `source="klines+flow"`."""
        from backend.probability import runner as runner_mod

        monkeypatch.setattr(runner_mod, "_load_day_snapshots", lambda *a, **k: [])

        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="race")

        monkeypatch.setattr(refresh_mod.subprocess, "run", fake_run)

        books_root = tmp_path / "books"
        rc = refresh_mod.main(
            [
                "--studies", "B",
                "--window-days", "2",
                "--enrich-flow",
                "--books-root", str(books_root),
                "--data-dir", str(tmp_path / "data"),
            ]
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["source"] == "klines+flow"
        assert payload["klines_refresh"]["attempted"] is True
        assert payload["klines_refresh"]["ok"] is False
        assert payload["cache_extend"]["attempted"] is True
        assert payload["cache_extend"]["ok"] is False
        assert payload["studies"][0]["error"] is None

    def test_all_studies_build_and_are_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        from backend.probability import runner as runner_mod
        from backend.probability.studies import seasonal

        monkeypatch.setattr(runner_mod, "_load_day_snapshots", lambda *a, **k: [])
        monkeypatch.setattr(
            seasonal, "load_klines_1m_fn", lambda *a, **k: None
        )

        books_root = tmp_path / "books"
        rc = refresh_mod.main(
            [
                "--studies", "all",
                "--window-days", "2",
                "--no-klines-refresh",  # never spawn a real download subprocess in this test
                "--books-root", str(books_root),
                "--data-dir", str(tmp_path / "data"),
            ]
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert {s["study_id"] for s in payload["studies"]} == {"A", "B", "C", "D", "E", "F"}
        assert all(s["error"] is None for s in payload["studies"])
        assert payload["klines_refresh"]["attempted"] is False
        assert payload["cache_extend"]["attempted"] is False

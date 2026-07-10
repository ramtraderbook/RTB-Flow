"""Tests fail-closed del writer marker de ambos recorders (B1/B2 del 8h report).

B1: si la sonda de liveness del PID holder es INDETERMINADA (None) —
tasklist lanzó, expiró, rc != 0, o estamos en POSIX sin tasklist — el
recorder NO debe robar el marker: rechaza el start y deja el marker intacto.
Solo un False confirmado (sonda limpia, PID ausente) habilita el barrido.

B2: la sonda es bloqueante (subprocess hasta 5s); start() es async y las
rutas FastAPI lo await-ean ⇒ debe correr off-loop (asyncio.to_thread), no
congelar el event loop (medido en prod: lags de 2.3-3.4s por recycle).
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time

import pytest

from backend.recorder.depth_hf_recorder import DepthHFRecorder
from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder


def _make_recorder(kind: str, tmpdir: str):
    if kind == "l2":
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
    else:
        rec = DepthHFRecorder(data_dir=tmpdir, symbol="btcusdt")
    return rec


def _write_marker(rec, pid: int) -> str:
    marker_path = rec._writer_marker_path
    os.makedirs(os.path.dirname(marker_path), exist_ok=True)
    with open(marker_path, "w", encoding="utf-8") as f:
        json.dump({"pid": pid, "started_at": "2020-01-01T00:00:00+00:00"}, f)
    with open(marker_path, "rb") as f:
        return f.read().decode("utf-8")


RECORDER_KINDS = ["l2", "hf"]


# ── B1: sonda indeterminada (None) ⇒ FAIL-CLOSED ─────────────────────────

@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_refuses_and_preserves_marker_when_liveness_indeterminate(
    kind: str, monkeypatch
) -> None:
    """Sonda None (indeterminada) ⇒ start() rechaza y el marker queda
    byte-idéntico en disco (nunca robar un marker no probado huérfano)."""
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: None,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            original = _write_marker(rec, pid=424242)

            ok = await rec.start()
            assert ok is False, "liveness indeterminada debe rechazar el start (fail-closed)"
            assert rec._running is False

            with open(rec._writer_marker_path, "rb") as f:
                assert f.read().decode("utf-8") == original, (
                    "el marker no debe tocarse cuando la liveness es indeterminada"
                )

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_refuses_when_probe_subprocess_raises(kind: str, monkeypatch) -> None:
    """Sonda que LANZA (p.ej. FileNotFoundError en POSIX sin tasklist, o
    TimeoutExpired) ⇒ indeterminada ⇒ rechazar, no robar."""
    import backend.utils.process_liveness as pl

    def boom(*args, **kwargs):
        raise FileNotFoundError("tasklist not found (POSIX)")

    monkeypatch.setattr(pl, "_IS_WINDOWS", True)  # forzar rama tasklist
    monkeypatch.setattr(pl.subprocess, "run", boom)

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            original = _write_marker(rec, pid=424242)

            ok = await rec.start()
            assert ok is False
            with open(rec._writer_marker_path, "rb") as f:
                assert f.read().decode("utf-8") == original

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_refuses_when_probe_returns_nonzero_rc(kind: str, monkeypatch) -> None:
    """tasklist con rc != 0 y stdout vacío ⇒ indeterminada ⇒ rechazar."""
    import backend.utils.process_liveness as pl
    from types import SimpleNamespace

    monkeypatch.setattr(pl, "_IS_WINDOWS", True)
    monkeypatch.setattr(
        pl.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr=""),
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            original = _write_marker(rec, pid=424242)

            ok = await rec.start()
            assert ok is False
            with open(rec._writer_marker_path, "rb") as f:
                assert f.read().decode("utf-8") == original

    asyncio.run(run())


# ── Comportamiento existente preservado ──────────────────────────────────

@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_refuses_when_holder_confirmed_alive(kind: str, monkeypatch) -> None:
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: True,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            _write_marker(rec, pid=424242)
            ok = await rec.start()
            assert ok is False
            assert os.path.exists(rec._writer_marker_path)

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_reclaims_marker_when_holder_confirmed_dead(kind: str, monkeypatch) -> None:
    """False confirmado ⇒ barrer y readquirir (el supervisor depende de esto
    para recuperarse de hard kills — pasó 3 veces en el run live de 8h)."""
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: False,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            _write_marker(rec, pid=424242)

            ok = await rec.start()
            assert ok is True, "PID confirmado muerto debe permitir readquirir el marker"
            with open(rec._writer_marker_path, encoding="utf-8") as f:
                assert json.load(f)["pid"] == os.getpid()
            await rec.stop()

    asyncio.run(run())


# ── C3: TOCTOU — compare-and-delete del marker stale ─────────────────────

@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_replace_stale_marker_aborts_if_content_changed(kind: str) -> None:
    """C3 (invariante directa): _replace_stale_writer_marker solo puede
    remover el marker si su contenido es byte-idéntico al que se sondeó.
    Si otro proceso ya lo reemplazó por uno fresco, abortar (False)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = _make_recorder(kind, tmpdir)
        probed = _write_marker(rec, pid=424242)

        # Otro writer reemplaza el marker entre la sonda y el remove
        fresh = _write_marker(rec, pid=555555)
        assert fresh != probed

        ok = rec._replace_stale_writer_marker(
            rec._writer_marker_path, json, expected_raw=probed
        )
        assert ok is False, "el marker cambió desde la sonda — no se puede robar"
        with open(rec._writer_marker_path, encoding="utf-8") as f:
            assert f.read() == fresh, "el marker fresco del otro writer debe quedar intacto"


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_toctou_interleaved_starts_yield_single_writer(kind: str, monkeypatch) -> None:
    """C3 (carrera real, determinística): dos recorders leen el MISMO marker
    stale (PID muerto) y sondean en paralelo. El primero re-adquiere; la
    sonda del segundo termina DESPUÉS (ventana ensanchada por to_thread) —
    sin compare-and-delete, el segundo borraría el marker FRESCO del primero
    y ambos creerían ser dueños del árbol (dos writers ⇒ corrupción)."""
    import threading

    both_probing = threading.Event()
    first_start_done = threading.Event()
    lock = threading.Lock()
    calls: list[int] = []

    def probe(pid, timeout_s=5.0):
        with lock:
            calls.append(pid)
            idx = len(calls)
        if idx == 1:
            # 1ra sonda: espera a que la 2da esté en vuelo (garantiza que
            # ambos starts leyeron el marker VIEJO antes de que nadie lo toque)
            both_probing.wait(timeout=10)
            return False
        both_probing.set()
        # 2da sonda: retorna recién cuando el primer start() ya re-adquirió
        first_start_done.wait(timeout=10)
        return False

    monkeypatch.setattr("backend.utils.process_liveness.pid_liveness", probe)

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec_a = _make_recorder(kind, tmpdir)
            rec_b = _make_recorder(kind, tmpdir)
            _write_marker(rec_a, pid=424242)

            t_a = asyncio.create_task(rec_a.start())
            t_b = asyncio.create_task(rec_b.start())
            done, pending = await asyncio.wait(
                {t_a, t_b}, return_when=asyncio.FIRST_COMPLETED
            )
            first_start_done.set()
            await asyncio.gather(*pending)

            results = sorted([t_a.result(), t_b.result()])
            assert results == [False, True], (
                f"exactamente UN start debe ganar el marker, obtuve {results} — "
                "dos True = dos writers sobre el mismo árbol (corrupción)"
            )
            assert os.path.exists(rec_a._writer_marker_path)
            winner = rec_a if t_a.result() else rec_b
            await winner.stop()

    asyncio.run(run())


# ── W7: stalemate con el PID propio ──────────────────────────────────────

@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_reclaims_own_leftover_marker(kind: str, monkeypatch) -> None:
    """W7: si un stop() previo de ESTA instancia no pudo borrar el marker, el
    marker tiene NUESTRO PID — sondearlo daría True para siempre y el recorder
    quedaría rechazado de por vida dentro del mismo proceso. Un marker propio
    (PID nuestro + esta instancia lo adquirió) es residuo ⇒ re-adquirir."""
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: True,  # el PID propio SIEMPRE está vivo
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            ok = await rec.start()
            assert ok is True

            # Simular un stop() que falló ANTES de liberar el marker: la
            # sesión se apaga pero el .writer_lock (con nuestro PID) queda.
            rec._running = False
            assert os.path.exists(rec._writer_marker_path)

            ok2 = await rec.start()
            assert ok2 is True, "un marker residual propio no debe causar stalemate de por vida"
            with open(rec._writer_marker_path, encoding="utf-8") as f:
                assert json.load(f)["pid"] == os.getpid()
            await rec.stop()

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_does_not_steal_marker_of_sibling_instance_same_process(
    kind: str, monkeypatch
) -> None:
    """W7 guard: un marker con nuestro PID pero adquirido por OTRA instancia
    de este mismo proceso NO es residuo propio — se rechaza (el flag
    _writer_marker_owned distingue los dos casos; el PID solo no puede)."""
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: True,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec_a = _make_recorder(kind, tmpdir)
            rec_b = _make_recorder(kind, tmpdir)
            assert await rec_a.start() is True
            assert await rec_b.start() is False, (
                "una segunda instancia del mismo proceso no puede robar el marker"
            )
            await rec_a.stop()

    asyncio.run(run())


# ── W3: la negativa debe ser observable y accionable ─────────────────────

@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_refusal_surfaces_last_start_error_in_status(kind: str, monkeypatch) -> None:
    """W3: un start() rechazado no puede ser un outage silencioso — el motivo
    debe quedar en get_status() (last_start_error) para supervisor/API."""
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: None,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            _write_marker(rec, pid=424242)

            ok = await rec.start()
            assert ok is False
            status = rec.get_status()
            err = status.get("last_start_error")
            assert err, "la negativa de start() debe surfacearse en get_status()"
            assert "424242" in str(err), "debe incluir el PID holder"
            assert ".writer_lock" in str(err), "debe incluir el path del marker"

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_successful_start_clears_last_start_error(kind: str, monkeypatch) -> None:
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: False,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            _write_marker(rec, pid=424242)

            rec._last_start_error = {"reason": "stale"}
            ok = await rec.start()
            assert ok is True
            assert rec.get_status().get("last_start_error") is None
            await rec.stop()

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_indeterminate_refusal_log_is_actionable(kind: str, monkeypatch, caplog) -> None:
    """W3: el ERROR de la negativa debe darle al operador el path del marker,
    el PID holder y el remedio manual — no una disyunción de 3 causas."""
    import logging

    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: None,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            _write_marker(rec, pid=424242)
            with caplog.at_level(logging.ERROR):
                assert await rec.start() is False

    asyncio.run(run())
    joined = " ".join(r.getMessage() for r in caplog.records)
    assert "424242" in joined
    assert ".writer_lock" in joined
    assert "clear-" in joined, "debe citar el comando manual de remedio (clear-*-marker)"


# ── W1 (JD round 2): nonce por instancia + flag limpiado en cada release ─

@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_release_clears_owned_flag_on_pid_mismatch(kind: str, monkeypatch) -> None:
    """W1: si el marker en disco pertenece a OTRO PID, nuestro claim terminó —
    el early-return de _release_writer_marker debe limpiar _writer_marker_owned
    (dejarlo True autoriza un futuro reclaim 'residuo propio' equivocado)."""
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: True,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            assert await rec.start() is True
            assert rec._writer_marker_owned is True

            # Otro proceso reemplazó el marker (PID ajeno)
            _write_marker(rec, pid=999999)
            rec._release_writer_marker()

            assert os.path.exists(rec._writer_marker_path), (
                "el marker ajeno debe preservarse"
            )
            assert rec._writer_marker_owned is False, (
                "el flag debe limpiarse: el marker en disco ya no es nuestro"
            )
            rec._running = False

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_stale_owned_flag_cannot_steal_sibling_reacquired_marker(
    kind: str, monkeypatch
) -> None:
    """W1 (escenario completo): A adquiere; el marker es reemplazado por un
    PID ajeno; el release de A early-returnea (PID mismatch); el marker ajeno
    desaparece y una instancia HERMANA B (mismo proceso) adquiere. El start()
    de A NO puede robar el marker de B usando su flag stale + PID compartido
    — el nonce por instancia distingue los markers del mismo PID."""
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: True,  # todo PID sondeado está vivo
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec_a = _make_recorder(kind, tmpdir)
            rec_b = _make_recorder(kind, tmpdir)

            assert await rec_a.start() is True
            # Reemplazo externo del marker (PID ajeno) + release de A
            _write_marker(rec_a, pid=999999)
            rec_a._release_writer_marker()  # early-return: PID mismatch
            rec_a._running = False

            # El marker ajeno desaparece; la hermana B adquiere legítimamente
            os.remove(rec_a._writer_marker_path)
            assert await rec_b.start() is True
            with open(rec_b._writer_marker_path, encoding="utf-8") as f:
                b_marker_raw = f.read()

            # A intenta arrancar: mismo PID en el marker, pero es de B
            ok = await rec_a.start()
            assert ok is False, (
                "el flag stale de A no puede autorizar el robo del marker de B "
                "(dos writers sobre el mismo árbol)"
            )
            with open(rec_b._writer_marker_path, encoding="utf-8") as f:
                assert f.read() == b_marker_raw, "el marker de B debe quedar intacto"
            await rec_b.stop()

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_old_format_marker_without_nonce_is_not_reclaimed_as_own(
    kind: str, monkeypatch
) -> None:
    """Backward-compat documentada: un marker escrito por el código anterior
    (sin nonce) NUNCA califica como 'residuo propio' — fail-closed: se
    rechaza el start (el remedio es clear-*-marker tras verificar a mano)."""
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: True,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            # Formato viejo: PID propio, sin campo nonce
            original = _write_marker(rec, pid=os.getpid())
            rec._writer_marker_owned = True  # flag como si hubiera adquirido

            ok = await rec.start()
            assert ok is False, "marker sin nonce no es verificablemente nuestro — fail-closed"
            with open(rec._writer_marker_path, encoding="utf-8") as f:
                assert f.read() == original

    asyncio.run(run())


# ── Observabilidad: causas del reclaim fallido distinguibles en el reason ─

@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_last_start_error_reason_is_reclaim_lock_busy_when_lock_held(
    kind: str, monkeypatch
) -> None:
    """Contención del reclaim lock (transitoria, benigna — la resuelve el
    retry del supervisor) debe surfacearse con su PROPIO reason estable en
    last_start_error, no colapsada con el conflicto de contenido (que puede
    ser un segundo writer real)."""
    from backend.utils.reclaim_lock import reclaim_lock, reclaim_lock_path

    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: False,  # holder confirmado muerto
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            _write_marker(rec, pid=424242)

            # Otro reclaim "en curso": el lock del SO está tomado.
            with reclaim_lock(reclaim_lock_path(rec._writer_marker_path)) as acquired:
                assert acquired is True
                ok = await rec.start()

            assert ok is False
            err = rec.get_status().get("last_start_error")
            assert err is not None
            assert err["reason"] == "reclaim_lock_busy", (
                f"la contención del lock debe tener reason propio, obtuve {err['reason']!r}"
            )
            assert "remedy" in err, "el reason benigno debe traer el remedio (esperar retry)"

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_last_start_error_reason_differs_for_content_conflict_vs_lock_busy(
    kind: str, monkeypatch
) -> None:
    """Conflicto de contenido bajo el lock (un competidor vivo ganó el marker)
    ⇒ reason distinto de reclaim_lock_busy: el operador debe poder distinguir
    'esperar' de 'investigar un segundo writer'."""
    calls: dict = {}

    def probe(pid, timeout_s=5.0):
        # Durante la sonda, un competidor reemplaza el marker (contenido nuevo)
        if "swapped" not in calls:
            calls["swapped"] = True
            _write_marker(calls["rec"], pid=555555)
        return False

    monkeypatch.setattr("backend.utils.process_liveness.pid_liveness", probe)

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            calls["rec"] = rec
            _write_marker(rec, pid=424242)

            ok = await rec.start()
            assert ok is False
            err = rec.get_status().get("last_start_error")
            assert err is not None
            assert err["reason"] == "marker_reacquired_by_other_process"
            assert err["reason"] != "reclaim_lock_busy"

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_last_start_error_reason_marker_recreated_during_reclaim(
    kind: str, monkeypatch
) -> None:
    """FileExistsError en el create O_EXCL del reclaim (alguien recreó el
    marker en la ventana remove→create) ⇒ reason propio, familia 'un
    competidor ganó' pero code path distinto del conflicto de contenido."""
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: False,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            _write_marker(rec, pid=424242)

            # Simular el O_EXCL perdido: el create SIEMPRE ve el marker ajeno
            # (como si un start() competidor lo recreara en la ventana).
            def always_exists(marker_path, json_module):
                raise FileExistsError(marker_path)

            monkeypatch.setattr(rec, "_create_writer_marker", always_exists)

            ok = await rec.start()
            assert ok is False
            err = rec.get_status().get("last_start_error")
            assert err is not None
            assert err["reason"] == "marker_recreated_during_reclaim"

    asyncio.run(run())


# ── B2: la sonda no bloquea el event loop ────────────────────────────────

@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_liveness_probe_does_not_block_event_loop(kind: str, monkeypatch) -> None:
    """Sonda lenta (300ms, simulando tasklist) ⇒ el loop sigue vivo durante
    start(). Antes del fix, subprocess.run corría inline en el loop y lo
    congelaba 2-3s por recycle ([LOOP-LAG] del 8h report)."""
    def slow_probe(pid, timeout_s=5.0):
        time.sleep(0.3)
        return True  # vivo ⇒ rechaza; solo medimos la responsividad del loop

    monkeypatch.setattr("backend.utils.process_liveness.pid_liveness", slow_probe)

    async def run() -> int:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            _write_marker(rec, pid=424242)

            ticks = 0

            async def ticker():
                nonlocal ticks
                while True:
                    ticks += 1
                    await asyncio.sleep(0.01)

            t = asyncio.ensure_future(ticker())
            try:
                ok = await rec.start()
                assert ok is False
            finally:
                t.cancel()
            return ticks

    ticks = asyncio.run(run())
    # Loop bloqueado 300ms ⇒ ticks ~1. Off-loop ⇒ >10 con margen.
    assert ticks > 10, f"start() bloqueó el event loop durante la sonda (ticks={ticks})"

"""CS-02a: tests del wrapper cooperativo de Uvicorn (scripts/cooperative_backend.py).

Protocolo one-shot local:
- ``control-dir/stop-<pid>.json``  -> pedido de parada ``{"token": "<secreto>"}``
- ``control-dir/receipt-<pid>.json`` -> recibo ATÓMICO solo tras un apagado
  cooperativo limpio (started, stop pedido, sin force_exit, lifespan sin fallo).

Los tests de proceso lanzan el wrapper REAL como subprocess contra una app
ASGI sintética, en loopback (127.0.0.1), puertos efímeros y directorios temp
de pytest. El env del hijo se sanitiza por whitelist: el hijo nunca hereda
credenciales del repo. Ningún test toca data/, logs/ ni red fuera de loopback.
"""

from __future__ import annotations

import importlib.util
import json
import os
import secrets
import socket
import subprocess
import contextlib
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
WRAPPER_PATH = REPO_ROOT / "scripts" / "cooperative_backend.py"

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# Whitelist de env para el hijo: NUNCA os.environ.copy() (evita fugar
# BINANCE_API_KEY, ANTHROPIC_API_KEY, tokens, etc. al proceso hijo).
_CHILD_ENV_ALLOWLIST = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
)


def _load_wrapper_module():
    """Carga el módulo del wrapper por ruta (scripts/ no es package)."""
    spec = importlib.util.spec_from_file_location("cooperative_backend", WRAPPER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def wrapper():
    return _load_wrapper_module()


@pytest.fixture(scope="module")
def app_dir(tmp_path_factory) -> Path:
    """App ASGI sintética importable, escrita en tmp (fuera del repo)."""
    directory = tmp_path_factory.mktemp("cooperative_backend_app")
    good_app = directory / "synth_app.py"
    good_app.write_text(
        "import json\n"
        "import os\n"
        "\n"
        "async def app(scope, receive, send):\n"
        "    if scope['type'] == 'lifespan':\n"
        "        while True:\n"
        "            message = await receive()\n"
        "            if message['type'] == 'lifespan.startup':\n"
        "                await send({'type': 'lifespan.startup.complete'})\n"
        "            elif message['type'] == 'lifespan.shutdown':\n"
        "                marker = os.environ['RTB_TEST_SHUTDOWN_MARKER']\n"
        "                with open(marker, 'w', encoding='utf-8') as fh:\n"
        "                    json.dump({'graceful': True}, fh)\n"
        "                await send({'type': 'lifespan.shutdown.complete'})\n"
        "        return\n"
        "    if scope['type'] == 'http':\n"
        "        body = b'ok'\n"
        "        await send({'type': 'http.response.start', 'status': 200,\n"
        "                    'headers': [(b'content-length', str(len(body)).encode())]})\n"
        "        await send({'type': 'http.response.body', 'body': body})\n",
        encoding="utf-8",
    )
    # Variante con lifespan.shutdown FALLIDO (envía lifespan.shutdown.failed).
    bad_app = directory / "synth_app_bad_lifespan.py"
    bad_app.write_text(
        "async def app(scope, receive, send):\n"
        "    if scope['type'] == 'lifespan':\n"
        "        while True:\n"
        "            message = await receive()\n"
        "            if message['type'] == 'lifespan.startup':\n"
        "                await send({'type': 'lifespan.startup.complete'})\n"
        "            elif message['type'] == 'lifespan.shutdown':\n"
        "                await send({'type': 'lifespan.shutdown.failed',\n"
        "                            'message': 'synthetic shutdown failure'})\n"
        "                return\n"
        "        return\n"
        "    if scope['type'] == 'http':\n"
        "        body = b'ok'\n"
        "        await send({'type': 'http.response.start', 'status': 200,\n"
        "                    'headers': [(b'content-length', str(len(body)).encode())]})\n"
        "        await send({'type': 'http.response.body', 'body': body})\n",
        encoding="utf-8",
    )
    return directory


def _child_env(token: str | None, shutdown_marker: Path | None) -> dict[str, str]:
    env = {key: os.environ[key] for key in _CHILD_ENV_ALLOWLIST if key in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if token is not None:
        env["RTB_BACKEND_STOP_TOKEN"] = token
    if shutdown_marker is not None:
        env["RTB_TEST_SHUTDOWN_MARKER"] = str(shutdown_marker)
    return env


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _launch(
    app_dir: Path,
    module_name: str,
    port: int,
    control_dir: Path,
    token: str | None,
    shutdown_marker: Path | None = None,
) -> subprocess.Popen:
    # Sin redirector: el handle Popen posee exactamente el runtime sintético.
    # La limpieza con kill/wait no deja un servidor descendiente sin dueño.
    from scripts.supervisor import _backend_python_executable
    env = _child_env(token, shutdown_marker)
    executable = _backend_python_executable(env)
    cmd = [
        executable, "-X", "utf8", str(WRAPPER_PATH),
        "--app", f"{module_name}:app",
        "--app-dir", str(app_dir),
        "--host", "127.0.0.1",
        "--port", str(port),
        "--control-dir", str(control_dir),
    ]
    return subprocess.Popen(
        cmd,
        cwd=str(app_dir),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
    )


def _wait_http_ready(port: int, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{port}/"
    last_exc: Exception | None = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, OSError) as exc:  # connection refused, etc.
            last_exc = exc
        time.sleep(0.15)
    raise AssertionError(f"synthetic server never became ready on {url}: {last_exc}")


class _Child:
    """Wrapper de subprocess con cleanup test-owned (mata si sigue vivo)."""

    def __init__(self, proc: subprocess.Popen) -> None:
        self.proc = proc

    @property
    def pid(self) -> int:
        return self.proc.pid

    def is_alive(self) -> bool:
        return self.proc.poll() is None

    def wait_exit(self, timeout: float = 30.0) -> int:
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise AssertionError(
                "cooperative backend did not exit after stop request"
            ) from exc

    def fail_with_output(self, message: str) -> AssertionError:
        """AssertionError que incluye el output del hijo (debug sin secretos)."""
        return AssertionError(f"{message}\n--- child output ---\n{self.output()}")

    def output(self) -> str:
        out, err = self.proc.communicate(timeout=10)
        return (out + err).decode("utf-8", "replace")

    def cleanup(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)
        if self.proc.stdout is not None:
            self.proc.stdout.close()
        if self.proc.stderr is not None:
            self.proc.stderr.close()


def _assert_no_token_leak(child: _Child, token: str) -> None:
    text = child.output()
    assert token not in text, "secret token leaked into child stdout/stderr"


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# ── Happy path: request válida → apagado graceful + receipt + exit 0 ─────────

def test_cooperative_stop_writes_receipt_and_shutdown_gracefully(
    wrapper, app_dir, tmp_path
):
    control_dir = tmp_path / "control"
    shutdown_marker = tmp_path / "shutdown_marker.json"
    token = secrets.token_hex(16)
    port = _free_port()
    child = _Child(
        _launch(app_dir, "synth_app", port, control_dir, token, shutdown_marker)
    )
    try:
        _wait_http_ready(port)
        pending = wrapper.pending_stop_path(control_dir, child.pid)
        receipt = wrapper.receipt_path(control_dir, child.pid)

        wrapper.write_stop_request(control_dir, child.pid, token)
        returncode = child.wait_exit()

        assert returncode == 0
        assert receipt.exists(), "receipt must be written after clean cooperative stop"
        data = _read_json(receipt)
        assert data["pid"] == child.pid, "receipt must bind the child PID"
        assert data["token"] == token, "receipt must bind the same shared token"
        # Apagado graceful: el lifespan de la app sintética corrió shutdown.
        assert shutdown_marker.exists(), "lifespan shutdown never ran"
        assert _read_json(shutdown_marker) == {"graceful": True}
        # One-shot: el pedido consumido se retira.
        assert not pending.exists(), "consumed stop request must be removed"
        # El recibo se escribe DESPUÉS de que serve() retorna (lifespan shutdown
        # corrió antes): orden marker <= receipt por mtime.
        assert (
            shutdown_marker.stat().st_mtime <= receipt.stat().st_mtime
        ), "receipt must be written after lifespan shutdown completed"
        _assert_no_token_leak(child, token)
    finally:
        child.cleanup()


# ── Token inválido: ignorado, sin receipt, el proceso sigue vivo ─────────────

def test_invalid_token_is_ignored(wrapper, app_dir, tmp_path):
    control_dir = tmp_path / "control"
    shutdown_marker = tmp_path / "shutdown_marker_invalid.json"
    token = secrets.token_hex(16)
    wrong_token = secrets.token_hex(16)
    assert wrong_token != token
    port = _free_port()
    child = _Child(
        _launch(app_dir, "synth_app", port, control_dir, token, shutdown_marker)
    )
    try:
        _wait_http_ready(port)
        pending = wrapper.pending_stop_path(control_dir, child.pid)

        wrapper.write_stop_request(control_dir, child.pid, wrong_token)
        time.sleep(2.0)
        assert child.is_alive(), "invalid token must NOT stop the server"
        assert not wrapper.receipt_path(
            control_dir, child.pid
        ).exists(), "invalid token must never produce a receipt"
        assert pending.exists(), "invalid request must stay pending (ignored, not consumed)"

        wrapper.write_stop_request(control_dir, child.pid, token)
        returncode = child.wait_exit()
        if returncode != 0:
            raise child.fail_with_output(f"expected exit 0 after valid stop, got {returncode}")
        assert wrapper.receipt_path(control_dir, child.pid).exists()
        assert shutdown_marker.exists(), "graceful shutdown must run after the valid request"
        _assert_no_token_leak(child, token)
    finally:
        child.cleanup()


# ── Lifespan con shutdown fallido: NO hay receipt ────────────────────────────

def test_failing_lifespan_shutdown_yields_no_receipt(wrapper, app_dir, tmp_path):
    control_dir = tmp_path / "control"
    token = secrets.token_hex(16)
    port = _free_port()
    child = _Child(_launch(app_dir, "synth_app_bad_lifespan", port, control_dir, token))
    try:
        _wait_http_ready(port)
        wrapper.write_stop_request(control_dir, child.pid, token)
        returncode = child.wait_exit()
        assert returncode != 0, "no receipt implies a non-zero exit code"
        assert not wrapper.receipt_path(
            control_dir, child.pid
        ).exists(), "failing lifespan shutdown must NOT produce a receipt"
        _assert_no_token_leak(child, token)
    finally:
        child.cleanup()


# ── Sin pedido: el servidor queda vivo hasta cleanup del dueño del test ──────

def test_no_request_server_stays_alive_until_test_owned_cleanup(
    wrapper, app_dir, tmp_path
):
    control_dir = tmp_path / "control"
    token = secrets.token_hex(16)
    port = _free_port()
    child = _Child(_launch(app_dir, "synth_app", port, control_dir, token))
    try:
        _wait_http_ready(port)
        time.sleep(1.5)
        assert child.is_alive(), "without a stop request the server must stay alive"
        assert not wrapper.receipt_path(
            control_dir, child.pid
        ).exists(), "no receipt without a stop request"
    finally:
        # Cleanup test-owned: el test es el dueño del proceso hijo.
        child.cleanup()
        assert not wrapper.receipt_path(control_dir, child.pid).exists()


# ── CLI: falta el token o el control-dir → fallo rápido, sin servidor ────────

def test_cli_fails_fast_without_stop_token(app_dir, tmp_path):
    port = _free_port()
    proc = _launch(app_dir, "synth_app", port, tmp_path / "control", token=None)
    try:
        returncode = proc.wait(timeout=15)
        assert returncode != 0, "missing RTB_BACKEND_STOP_TOKEN must fail the CLI"
        out, err = proc.communicate(timeout=10)
        text = (out + err).decode("utf-8", "replace")
        # Debe ser NUESTRO gate de validación, no un crash de import:
        assert "RTB_BACKEND_STOP_TOKEN" in text
        assert "Traceback" not in text, "token gate must fail fast, not crash"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


def test_cli_fails_without_control_dir_arg(app_dir, tmp_path):
    token = secrets.token_hex(16)
    cmd = [
        sys.executable, "-X", "utf8", str(WRAPPER_PATH),
        "--app", "synth_app:app",
        "--app-dir", str(app_dir),
        "--host", "127.0.0.1",
        "--port", str(_free_port()),
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=str(app_dir),
        env=_child_env(token, None),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
    )
    try:
        returncode = proc.wait(timeout=15)
        assert returncode != 0, "missing --control-dir must fail the CLI"
        out, err = proc.communicate(timeout=10)
        text = (out + err).decode("utf-8", "replace")
        # Debe ser el gate de argparse, no un crash de import:
        assert "--control-dir" in text
        assert "Traceback" not in text, "argparse gate must fail fast, not crash"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


# ── Unidades in-process: parseo fail-closed y binding de filename ────────────


# ── lifespan_shutdown_was_clean: veredicto fail-closed estricto (attrs) ──────

class TestLifespanShutdownWasCleanStrictAttrs:
    """El veredicto de lifespan limpio exige el feature de lifespan PRESENTE y
    ``shutdown_failed``/``error_occurred`` ambos EXPLÍCITAMENTE ``False`` (bool).
    Ausencia del lifespan, atributos ausentes, ``None`` o tipos inesperados ⇒
    ``False`` (sin recibo). El viejo ``getattr(..., False)`` era fail-open: un
    lifespan sin los atributos (o con ``None``/``0``) pasaba como limpio."""

    @staticmethod
    def _server(lifespan):
        return SimpleNamespace(lifespan=lifespan)

    def test_explicit_false_for_both_flags_is_clean(self, wrapper):
        lifespan = SimpleNamespace(shutdown_failed=False, error_occurred=False)
        assert wrapper.lifespan_shutdown_was_clean(self._server(lifespan)) is True

    def test_missing_lifespan_feature_is_not_clean(self, wrapper):
        assert wrapper.lifespan_shutdown_was_clean(SimpleNamespace()) is False
        assert wrapper.lifespan_shutdown_was_clean(SimpleNamespace(lifespan=None)) is False

    def test_missing_shutdown_failed_attr_is_not_clean(self, wrapper):
        lifespan = SimpleNamespace(error_occurred=False)  # shutdown_failed ausente
        assert wrapper.lifespan_shutdown_was_clean(self._server(lifespan)) is False

    def test_missing_error_occurred_attr_is_not_clean(self, wrapper):
        lifespan = SimpleNamespace(shutdown_failed=False)  # error_occurred ausente
        assert wrapper.lifespan_shutdown_was_clean(self._server(lifespan)) is False

    def test_none_attrs_are_not_clean(self, wrapper):
        lifespan = SimpleNamespace(shutdown_failed=None, error_occurred=None)
        assert wrapper.lifespan_shutdown_was_clean(self._server(lifespan)) is False

    @pytest.mark.parametrize("bad", [0, 1, "no", True])
    def test_unexpected_attr_types_are_not_clean(self, wrapper, bad):
        lifespan = SimpleNamespace(shutdown_failed=bad, error_occurred=False)
        assert wrapper.lifespan_shutdown_was_clean(self._server(lifespan)) is False
        lifespan = SimpleNamespace(shutdown_failed=False, error_occurred=bad)
        assert wrapper.lifespan_shutdown_was_clean(self._server(lifespan)) is False


def test_stop_request_roundtrip_and_filename_binding(wrapper, tmp_path):
    control_dir = tmp_path / "control"
    wrapper.write_stop_request(control_dir, 4242, "x" * 32)
    expected = control_dir / "stop-4242.json"
    assert expected.exists(), "pending marker filename must be bound to the pid"
    assert wrapper.read_stop_request(expected) == "x" * 32
    # Un pid distinto tiene su propio filename: no hay cross-talk.
    assert not wrapper.pending_stop_path(control_dir, 4243).exists()


def test_read_stop_request_is_fail_closed(wrapper, tmp_path):
    control_dir = tmp_path / "control"
    control_dir.mkdir()
    cases = {
        "not-json": b"garbage",
        "not-object": b'["x" * 32]',
        "missing-token": b'{"tok": "x"}',
        "extra-keys": b'{"token": "' + b"x" * 32 + b'", "extra": 1}',
        "non-string-token": b'{"token": 123}',
        "too-large": b'{"token": "' + b"x" * 8192 + b'"}',
    }
    for name, raw in cases.items():
        path = control_dir / f"stop-9999-{name}.json"
        path.write_bytes(raw)
        assert wrapper.read_stop_request(path) is None, f"case {name} must be rejected"
    # Archivo inexistente -> None (fail-closed).
    assert wrapper.read_stop_request(control_dir / "stop-0000.json") is None


def test_token_must_match_constant_time(wrapper):
    assert wrapper.token_matches("a" * 32, "a" * 32) is True
    assert wrapper.token_matches("a" * 32, "b" * 32) is False
    assert wrapper.token_matches("a" * 32, "a" * 31) is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows symlink probe")
def test_read_stop_request_rejects_symlink(wrapper, tmp_path):
    control_dir = tmp_path / "control"
    control_dir.mkdir()
    target = tmp_path / "real.json"
    target.write_text(json.dumps({"token": "y" * 32}), encoding="utf-8")
    link = control_dir / "stop-7777.json"
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("symlink creation not permitted for this user")
    assert wrapper.read_stop_request(link) is None, "symlinked control file must be rejected"


# ── Incident 2026-11-13: a never-ending request must not hang the stop ────────

_HANGING_APP = (
    "import asyncio\n"
    "import json\n"
    "import os\n"
    "\n"
    "async def app(scope, receive, send):\n"
    "    if scope['type'] == 'lifespan':\n"
    "        while True:\n"
    "            message = await receive()\n"
    "            if message['type'] == 'lifespan.startup':\n"
    "                await send({'type': 'lifespan.startup.complete'})\n"
    "            elif message['type'] == 'lifespan.shutdown':\n"
    "                with open(os.environ['RTB_TEST_SHUTDOWN_MARKER'], 'w', encoding='utf-8') as fh:\n"
    "                    json.dump({'graceful': True}, fh)\n"
    "                await send({'type': 'lifespan.shutdown.complete'})\n"
    "        return\n"
    "    if scope['type'] == 'http':\n"
    "        if scope['path'] == '/hang':\n"
    "            with open(os.environ['RTB_TEST_SHUTDOWN_MARKER'] + '.entered', 'w') as fh:\n"
    "                fh.write('entered')\n"
    "            await asyncio.Event().wait()  # never responds, ignores disconnect\n"
    "        body = b'ok'\n"
    "        await send({'type': 'http.response.start', 'status': 200,\n"
    "                    'headers': [(b'content-length', str(len(body)).encode())]})\n"
    "        await send({'type': 'http.response.body', 'body': body})\n"
)


def test_hanging_request_is_cancelled_and_lifespan_still_flushes(wrapper, tmp_path):
    """A request task that never finishes used to keep uvicorn in
    "Waiting for background tasks to complete" forever (port closed, process
    alive, no receipt), so the fail-closed supervisor could never restart it.
    The stop must now finish within the graceful-shutdown bound, still run the
    lifespan shutdown (recorder flush) and write a clean receipt."""
    import threading

    app_dir = tmp_path / "hang_app"
    app_dir.mkdir()
    (app_dir / "synth_app_hang.py").write_text(_HANGING_APP, encoding="utf-8")
    control_dir = tmp_path / "control"
    shutdown_marker = tmp_path / "shutdown_marker.json"
    token = secrets.token_hex(16)
    port = _free_port()
    child = _Child(_launch(app_dir, "synth_app_hang", port, control_dir, token, shutdown_marker))

    def _hang():
        with contextlib.suppress(Exception):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/hang", timeout=60)

    hanger = threading.Thread(target=_hang, daemon=True)
    try:
        _wait_http_ready(port)
        hanger.start()
        entered = Path(str(shutdown_marker) + ".entered")
        deadline = time.monotonic() + 10
        while not entered.exists():  # the /hang request really reached the app
            assert time.monotonic() < deadline, "hanging request never reached the app"
            time.sleep(0.02)
        started = time.monotonic()
        wrapper.write_stop_request(control_dir, child.pid, token)
        returncode = child.wait_exit(timeout=wrapper.DEFAULT_GRACEFUL_SHUTDOWN_S + 15)
        elapsed = time.monotonic() - started
        assert returncode == 0
        assert elapsed < wrapper.DEFAULT_GRACEFUL_SHUTDOWN_S + 10
        assert wrapper.receipt_path(control_dir, child.pid).exists()
        assert _read_json(shutdown_marker) == {"graceful": True}
        _assert_no_token_leak(child, token)
    finally:
        child.cleanup()
        hanger.join(timeout=5)


def test_graceful_shutdown_timeout_must_be_positive(app_dir, tmp_path):
    proc = subprocess.run(
        [sys.executable, str(WRAPPER_PATH), "--app", "synth_app:app", "--app-dir", str(app_dir),
         "--host", "127.0.0.1", "--port", str(_free_port()), "--control-dir", str(tmp_path / "c"),
         "--graceful-shutdown-timeout", "0"],
        env=_child_env(secrets.token_hex(16), None), capture_output=True, text=True, timeout=30)
    assert proc.returncode == 2
    assert "--graceful-shutdown-timeout must be a finite number > 0" in proc.stderr


@pytest.mark.parametrize("value", ["inf", "-inf", "nan", "0", "-1"])
def test_timeout_is_finite_positive_before_start(wrapper, tmp_path, monkeypatch, capsys, value):
    """inf would reach uvicorn as wait_for(timeout=inf): no bound, the 2026-11-13 hang again."""
    monkeypatch.setenv("RTB_BACKEND_STOP_TOKEN", "a" * 32)

    def forbidden(*args, **kwargs):
        pytest.fail("invalid timeout reached Uvicorn configuration")

    monkeypatch.setattr(wrapper.uvicorn, "Config", forbidden)
    control = tmp_path / "control"
    assert wrapper.main([
        "--app", "unused:app", "--app-dir", str(tmp_path),
        "--host", "127.0.0.1", "--port", "0",
        "--control-dir", str(control),
        "--graceful-shutdown-timeout=" + value,
    ]) == 2
    assert capsys.readouterr().err == "error: --graceful-shutdown-timeout must be a finite number > 0\n"
    assert not control.exists()


@pytest.mark.parametrize("forwarded_allow_ips", [None, "*"])
def test_data_wrapper_preserves_transport_peer(
    wrapper, tmp_path, monkeypatch, forwarded_allow_ips
):
    """Data's network allowlist must see the TCP peer, never X-Forwarded-For."""
    import asyncio

    if forwarded_allow_ips is None:
        monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    else:
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", forwarded_allow_ips)

    peers = [("127.0.0.1", 1234), ("100.64.0.1", 1234)]
    seen = []

    async def sink(scope, receive, send):
        seen.append(scope["client"])

    class ProbeServer:
        def __init__(self, config, *_args, **_kwargs):
            self.config = config

        def run(self):
            self.config.app = sink
            self.config.load()
            for peer in peers:
                scope = {
                    "type": "http",
                    "client": peer,
                    "headers": [(b"x-forwarded-for", b"192.0.2.10")],
                }
                asyncio.run(self.config.loaded_app(scope, None, None))

    monkeypatch.setattr(wrapper, "token_from_env", object)
    monkeypatch.setattr(wrapper, "CooperativeUvicornServer", ProbeServer)
    monkeypatch.setattr(wrapper, "maybe_write_receipt", lambda *_: False)
    assert wrapper.main([
        "--app", "backend.main:app", "--app-dir", str(tmp_path),
        "--host", "0.0.0.0", "--port", "8000",
        "--control-dir", str(tmp_path),
    ]) == wrapper.EXIT_NO_RECEIPT
    assert seen == peers


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows IOCP only')
def test_retried_acceptex_failure_has_no_unhandled_task(wrapper):
    import asyncio
    import socket
    with asyncio.Runner(loop_factory=wrapper.AcceptResilientProactorEventLoop) as runner:
        async def run():
            loop = asyncio.get_running_loop()
            errors = []
            loop.set_exception_handler(lambda _, ctx: errors.append(ctx['message']))
            fault = loop.create_future()
            accepted = asyncio.Event()
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            register = loop._proactor._register
            def inject(ov, obj, callback):
                def finish(*args):
                    if obj is listener and not fault.done():
                        fault.set_result(None)
                        raise OSError(22, 'network name deleted', None, 64)
                    return callback(*args)
                return register(ov, obj, finish)
            class Protocol(asyncio.Protocol):
                def connection_made(self, transport):
                    accepted.set()
                    transport.close()
            loop._proactor._register = inject
            server = await loop.create_server(Protocol, sock=listener)
            try:
                for i in range(2):
                    _, writer = await asyncio.wait_for(asyncio.open_connection('127.0.0.1', port), 2)
                    writer.close()
                    await writer.wait_closed()
                    if i == 0:
                        await asyncio.wait_for(fault, 2)
                await asyncio.wait_for(accepted.wait(), 2)
                await asyncio.sleep(0)
            finally:
                server.close()
                await server.wait_closed()
            assert errors == []
        runner.run(run())


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows IOCP only')
def test_resilient_loop_delegates_unrelated_exception_context(wrapper):
    loop = wrapper.AcceptResilientProactorEventLoop()
    try:
        seen = []
        loop.set_exception_handler(lambda _, context: seen.append(context))
        context = {'message': 'other error', 'exception': OSError(22, 'error', None, 64)}
        loop.call_exception_handler(context)
        assert seen == [context]
    finally:
        loop.close()


def test_resilient_accept_outcomes(wrapper):
    import asyncio
    import logging

    async def exercise():
        loop = asyncio.get_running_loop()
        listener = SimpleNamespace(fileno=lambda: 42)
        for synchronous in (False, True):
            calls = []
            def accept(sock):
                calls.append(sock)
                if len(calls) == 1 and synchronous:
                    raise ConnectionResetError('reset')
                future = loop.create_future()
                if len(calls) == 1:
                    future.set_exception(ConnectionAbortedError('aborted'))
                else:
                    future.set_result(('connection', 'address'))
                return future
            result = await wrapper.make_resilient_accept(loop, accept, logger=logging.getLogger('test'))(listener)
            assert result == ('connection', 'address') and len(calls) == 2
            assert listener.fileno() == 42
        for error, fd in ((OSError('fatal'), 42), (ConnectionResetError('closed'), -1)):
            def fail(sock):
                future = loop.create_future()
                future.set_exception(error)
                return future
            with pytest.raises(type(error)) as caught:
                await wrapper.make_resilient_accept(loop, fail, logger=logging.getLogger('test'))(SimpleNamespace(fileno=lambda: fd))
            assert caught.value is error
        inner = loop.create_future()
        outer = wrapper.make_resilient_accept(loop, lambda sock: inner, logger=logging.getLogger('test'))(listener)
        outer.cancel()
        await asyncio.sleep(0)
        assert inner.cancelled()
    asyncio.run(exercise())


def test_run_uses_windows_loop(wrapper, monkeypatch, tmp_path):
    import asyncio
    import uvicorn
    seen = []
    class Runner:
        def __init__(self, *, loop_factory):
            seen.append(loop_factory)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def run(self, coro):
            coro.close()
    monkeypatch.setattr(wrapper.sys, 'platform', 'win32')
    monkeypatch.setattr(asyncio, 'Runner', Runner)
    server = wrapper.CooperativeUvicornServer(uvicorn.Config('unused:app'), tmp_path, 'a' * 32)
    server.run()
    assert seen == [wrapper.AcceptResilientProactorEventLoop]


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows proactor only')
def test_real_proactor_accept_recovery(wrapper):
    import asyncio
    import logging

    def probe(loop, resilient):
        async def run():
            original = loop._proactor.accept
            if resilient:
                # Replace the underlying accept with a one-shot fault injector.
                original = loop._resilient_original_accept
            calls = 0
            def injected(sock):
                nonlocal calls
                calls += 1
                if calls == 1:
                    future = loop.create_future()
                    future.set_exception(OSError(22, 'network name deleted', None, 64))
                    return future
                return original(sock)
            if resilient:
                loop._resilient_original_accept = injected
            else:
                loop._proactor.accept = injected
            accepted = asyncio.Queue()
            class Protocol(asyncio.Protocol):
                def connection_made(self, transport):
                    accepted.put_nowait(True)
                    transport.close()
            server = await loop.create_server(Protocol, '127.0.0.1', 0)
            sock = server.sockets[0]
            port = sock.getsockname()[1]
            try:
                await asyncio.sleep(0.1)
                if not resilient:
                    assert sock.fileno() == -1
                else:
                    for _ in range(2):
                        reader, writer = await asyncio.open_connection('127.0.0.1', port)
                        await asyncio.wait_for(accepted.get(), 2)
                        writer.close()
                        await writer.wait_closed()
                    assert sock.fileno() != -1
            finally:
                server.close()
                await server.wait_closed()
        try:
            loop.run_until_complete(run())
        finally:
            loop.close()
    probe(asyncio.ProactorEventLoop(), False)
    probe(wrapper.AcceptResilientProactorEventLoop(), True)

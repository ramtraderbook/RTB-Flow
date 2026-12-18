"""El test del testigo no arranca RTB ni realiza conexiones de red."""

import asyncio
import hashlib
import json
import time
from contextlib import asynccontextmanager

import pytest

from scripts import capture_l2_witness as witness


def frame(first, last, prev):
    return (f'{{ "e":"depthUpdate", "E":1234, "T":1233, "s":"BTCUSDT", '
            f'"U":{first}, "u":{last}, "pu":{prev}, '
            '"b":[["100.10","0"]], "a":[["101.10","2.30"]] }')


def snapshot(last):
    return (f'{{ "lastUpdateId":{last}, "E":1235, "T":1234, '
            '"bids":[["100.10","1.00"]], "asks":[["101.10","2.00"]] }').encode()


@pytest.fixture
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr(witness.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(witness, "_free_bytes", lambda _: 101 << 30)
    calls = []

    def setup(frames, seed=103, status=200):
        class Stream:
            async def recv(self):
                await asyncio.sleep(0)
                if frames:
                    item = frames.pop(0)
                    if isinstance(item, Exception):
                        raise item
                    calls.append("recv")
                    return item
                await asyncio.Future()

        @asynccontextmanager
        async def open_stream():
            calls.append("open")
            try:
                yield Stream()
            finally:
                calls.append("close")

        async def fetch_snapshot():
            calls.append("get")
            return status, snapshot(seed)

        monkeypatch.setattr(witness, "_open_stream", open_stream)
        monkeypatch.setattr(witness, "_fetch_snapshot", fetch_snapshot)
        return calls

    setup([])
    return setup


def request(name="run"):
    return ["--capture-live", "--name", name, "--seconds", "1"]


def records(root):
    raw = (root / "capture.jsonl").read_bytes()
    return raw, [json.loads(line) for line in raw.splitlines()]


def test_exact_payloads_boundaries_and_manifest(offline, tmp_path, capsys):
    frames = [frame(100, 102, 99), frame(103, 105, 102), frame(107, 108, 105)]
    calls = offline(frames.copy())
    assert witness.main(request()) == 0
    root = tmp_path / "run"
    assert capsys.readouterr() == (f"Witness complete: {root / 'manifest.json'}\n", "")
    assert calls[:2] == ["open", "recv"]
    assert calls.count("get") == 1 and calls[-1] == "close"
    raw, journal = records(root)
    assert journal[0]["kind"] == "ws_open"
    assert journal[-1]["kind"] == "ws_close"
    assert journal[-1]["reason"] == "duration_elapsed"
    assert {row["connection"] for row in journal} == {1}
    assert all(row["utc_ns"] > 0 for row in journal)
    assert [row["monotonic_ns"] for row in journal] == sorted(row["monotonic_ns"] for row in journal)
    events = [row for row in journal if row["kind"] == "ws_message"]
    assert [row["raw"] for row in events] == frames
    assert [(row["U"], row["u"], row["pu"], row["E"], row["T"]) for row in events] == [
        (100, 102, 99, 1234, 1233), (103, 105, 102, 1234, 1233), (107, 108, 105, 1234, 1233),
    ]
    rest = [row for row in journal if row["kind"].startswith("rest_")]
    assert [row["kind"] for row in rest] == ["rest_request", "rest_response"]
    assert rest[1]["raw"].encode() == snapshot(103)
    assert rest[1]["lastUpdateId"] == 103
    manifest = json.loads((root / "manifest.json").read_bytes())
    assert manifest["status"] == "complete"
    assert manifest["file"] == {"path": "capture.jsonl", "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    assert (manifest["snapshot_last_update_id"], manifest["bridge_final_u"], manifest["last_u"]) == (103, 105, 108)
    assert manifest["ws_messages"] == 3


@pytest.mark.parametrize("frames,seed,status,error", [
    ([frame(100, 102, 99), frame(103, 105, 101)], 101, 200, "WS sequence break"),
    ([frame(100, 102, 99), frame(100, 102, 99)], 101, 200, "WS sequence break"),
    ([frame(100, 102, 99), '{broken'], 101, 200, "invalid WS depth message"),
    ([frame(100, 102, 99), EOFError()], 101, 200, "connection failed: EOFError"),
    ([frame(100, 102, 99), TimeoutError()], 101, 200, "connection failed: TimeoutError"),
    ([frame(100, 102, 99)], 101, 429, "REST status 429"),
    ([frame(100, 102, 99)], 0, 200, "invalid REST depth response"),
    ([frame(100, 102, 99)], 105, 200, "no WS bridge to REST lastUpdateId"),
    ([frame(100, 102, 99)], 98, 200, "no WS bridge to REST lastUpdateId"),
    ([frame(100, 105, 104)], 103, 200, "no WS bridge to REST lastUpdateId"),
])
def test_capture_failure_never_commits(offline, tmp_path, capsys, frames, seed, status, error):
    calls = offline(frames.copy(), seed, status)
    assert witness.main(request()) == 1
    assert capsys.readouterr() == ("", f"Witness incomplete: {error}\n")
    root = tmp_path / "run"
    assert sorted(p.name for p in root.iterdir()) == ["capture.jsonl"]
    _, journal = records(root)
    assert journal[-1]["kind"] == "ws_close"
    assert journal[-1]["reason"] == error
    assert [x["raw"] for x in journal if x["kind"] == "ws_message"] == [
        x for x in frames if isinstance(x, str)
    ]
    assert calls.count("open") == calls.count("close") == 1


def test_exact_snapshot_predecessor_does_not_require_adjacent_ids(offline, tmp_path):
    offline([frame(105, 108, 102)], seed=102)
    assert witness.main(request()) == 0
    assert json.loads((tmp_path / "run" / "manifest.json").read_bytes())["bridge_final_u"] == 108


@pytest.mark.parametrize("args", [[], ["--name", "run", "--seconds", "1"], request("../escape"),
                                  request("NUL"), request()[:-1] + ["0"], request()[:-1] + ["901"]])
def test_default_and_invalid_invocations_do_not_touch_disk_or_transport(offline, tmp_path, capsys, args):
    calls = offline([])
    with pytest.raises(SystemExit) as exc:
        witness.main(args)
    assert exc.value.code == 2
    out = capsys.readouterr()
    assert out.out == "" and "error:" in out.err
    assert calls == [] and list(tmp_path.iterdir()) == []


def test_help_is_offline(offline, tmp_path, capsys):
    calls = offline([])
    with pytest.raises(SystemExit) as exc:
        witness.main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr()
    assert "--capture-live" in out.out and out.err == ""
    assert calls == [] and list(tmp_path.iterdir()) == []


def test_disk_floor_blocks_before_open_and_mid_capture(offline, tmp_path, monkeypatch, capsys):
    calls = offline([frame(100, 102, 99)])
    monkeypatch.setattr(witness, "_free_bytes", lambda _: (100 << 30) - 1)
    assert witness.main(request()) == 1
    assert capsys.readouterr() == ("", "Witness incomplete: free space would fall below 100 GiB\n")
    assert calls == [] and list(tmp_path.iterdir()) == []

    def free(_):
        return (99 if "recv" in calls else 101) << 30

    monkeypatch.setattr(witness, "_free_bytes", free)
    assert witness.main(request()) == 1
    assert capsys.readouterr() == ("", "Witness incomplete: free space would fall below 100 GiB\n")
    assert calls == ["open", "recv", "close"]
    assert [p.name for p in (tmp_path / "run").iterdir()] == ["capture.jsonl"]


def test_existing_directory_unchanged(offline, tmp_path, capsys):
    calls = offline([])
    root = tmp_path / "run"
    root.mkdir()
    (root / "capture.jsonl").write_bytes(b"existing")
    assert witness.main(request()) == 1
    assert capsys.readouterr() == ("", "Witness incomplete: output already exists\n")
    assert calls == []
    assert sorted(p.name for p in root.iterdir()) == ["capture.jsonl"]
    assert (root / "capture.jsonl").read_bytes() == b"existing"


def test_idle_is_not_a_complete_quiet_capture(offline, tmp_path, monkeypatch, capsys):
    calls = offline([frame(100, 102, 99)], seed=101)
    monkeypatch.setattr(witness, "WS_IDLE_SECONDS", 0.05)
    assert witness.main(request()) == 1
    assert capsys.readouterr() == ("", "Witness incomplete: WS idle timeout\n")
    assert calls[-1] == "close"
    assert not (tmp_path / "run" / "manifest.json").exists()


def test_manifest_publish_failure_leaves_no_completion_marker(offline, tmp_path, monkeypatch, capsys):
    offline([frame(100, 102, 99)], seed=101)

    def no_link(src, dst):
        raise OSError("no hard links on this volume")

    monkeypatch.setattr(witness.os, "link", no_link)
    assert witness.main(request()) == 1
    assert capsys.readouterr() == ("", "Witness incomplete: OSError\n")
    assert sorted(p.name for p in (tmp_path / "run").iterdir()) == ["capture.jsonl", "manifest.pending"]


def test_verifier_rejects_rest_that_returns_after_window(offline, tmp_path, monkeypatch, capsys):
    calls = offline([frame(103, 105, 102)])

    async def late():
        calls.append("get")
        await asyncio.sleep(0.8)
        time.sleep(0.28)  # Simula trabajo síncrono que retrasa el timer del loop.
        return 200, snapshot(103)

    monkeypatch.setattr(witness, "_fetch_snapshot", late)
    code = witness.main(request())
    root = tmp_path / "run"
    _, journal = records(root)
    response = next(row for row in journal if row["kind"] == "rest_response")
    assert response["monotonic_ns"] - journal[0]["monotonic_ns"] >= 1_000_000_000
    assert response["raw"].encode() == snapshot(103) and "lastUpdateId" not in response
    assert code == 1
    assert capsys.readouterr() == ("", "Witness incomplete: REST did not finish in the capture window\n")
    assert journal[-1]["reason"] == "REST did not finish in the capture window"
    assert [p.name for p in root.iterdir()] == ["capture.jsonl"]
    assert calls == ["open", "recv", "get", "close"]


@pytest.mark.parametrize("replacement", [b'1.01', b'10.01'], ids=["same-length", "changed-length"])
def test_verifier_rejects_journal_changed_at_transport_shutdown(offline, tmp_path, monkeypatch, capsys, replacement):
    calls = offline([frame(103, 105, 102)])
    original_open = witness._open_stream
    root = tmp_path / "run"
    path = root / "capture.jsonl"

    @asynccontextmanager
    async def mutating_stream():
        async with original_open() as stream:
            yield stream
        raw = path.read_bytes()
        assert raw.count(b'1.00') == 1
        path.write_bytes(raw.replace(b'1.00', replacement))

    monkeypatch.setattr(witness, "_open_stream", mutating_stream)
    assert witness.main(request()) == 1
    assert capsys.readouterr() == ("", "Witness incomplete: persisted journal does not match writes\n")
    assert [p.name for p in root.iterdir()] == ["capture.jsonl"]
    assert replacement in path.read_bytes()
    assert calls == ["open", "recv", "get", "close"]


@pytest.mark.parametrize("bids", [
    b'[["100.10","1.00"],["100.1","1.01"]]',
    b'[["100.10","1.00"],["102.10","1.00"]]',
    b'[["101.1","1.00"]]',
], ids=["duplicate-price", "crossed", "locked"])
def test_verifier_rejects_ambiguous_rest_levels(offline, tmp_path, monkeypatch, capsys, bids):
    calls = offline([frame(103, 105, 102)])
    body = snapshot(103).replace(b'[["100.10","1.00"]]', bids)

    async def invalid_snapshot():
        calls.append("get")
        return 200, body

    monkeypatch.setattr(witness, "_fetch_snapshot", invalid_snapshot)
    assert witness.main(request()) == 1
    assert capsys.readouterr() == ("", "Witness incomplete: invalid REST depth response\n")
    root = tmp_path / "run"
    assert [p.name for p in root.iterdir()] == ["capture.jsonl"]
    _, journal = records(root)
    rest = next(row for row in journal if row["kind"] == "rest_response")
    assert rest["raw"].encode() == body and "lastUpdateId" not in rest
    assert journal[-1]["reason"] == "invalid REST depth response"
    assert calls == ["open", "recv", "get", "close"]


def test_verifier_rejects_conflicting_ws_price(offline, tmp_path, capsys):
    invalid = frame(103, 105, 102).replace('[["101.10","2.30"]]', '[["101.10","2.30"],["101.1","0"]]')
    calls = offline([frame(100, 102, 99), invalid])
    assert witness.main(request()) == 1
    assert capsys.readouterr() == ("", "Witness incomplete: invalid WS depth message\n")
    root = tmp_path / "run"
    assert [p.name for p in root.iterdir()] == ["capture.jsonl"]
    _, journal = records(root)
    messages = [row for row in journal if row["kind"] == "ws_message"]
    assert messages[-1]["raw"] == invalid and "u" not in messages[-1]
    assert journal[-1]["reason"] == "invalid WS depth message"
    assert calls.count("open") == calls.count("close") == 1


@pytest.mark.parametrize("flag,args", [
    ("--seconds", request()[:-1] + ["901", "--seconds", "1"]),
    ("--name", request() + ["--name=other"]),
])
def test_verifier_rejects_repeated_options_before_capture(offline, tmp_path, capsys, flag, args):
    calls = offline([frame(103, 105, 102)])
    with pytest.raises(SystemExit) as exc:
        witness.main(args)
    assert exc.value.code == 2
    out = capsys.readouterr()
    assert out.out == "" and out.err.splitlines()[-1].endswith(f"error: {flag} must be provided exactly once")
    assert calls == [] and list(tmp_path.iterdir()) == []


def test_equivalent_nonconflicting_levels_remain_observable(offline, tmp_path, monkeypatch, capsys):
    message = frame(103, 105, 102).replace(
        '[["101.10","2.30"]]', '[["101.10","2.30"],["101.1","2.300"]]',
    )
    body = snapshot(103).replace(b'[["100.10","1.00"]]', b'[["100.10","1.00"],["100.1","1.0"]]')
    calls = offline([message])

    async def fetch():
        calls.append("get")
        return 200, body

    monkeypatch.setattr(witness, "_fetch_snapshot", fetch)
    assert witness.main(request()) == 0
    root = tmp_path / "run"
    assert capsys.readouterr() == (f"Witness complete: {root / 'manifest.json'}\n", "")
    assert calls == ["open", "recv", "get", "close"]
    _, journal = records(root)
    assert next(row for row in journal if row["kind"] == "rest_response")["raw"].encode() == body
    assert next(row for row in journal if row["kind"] == "ws_message")["raw"] == message
    assert json.loads((root / "manifest.json").read_bytes())["bridge_final_u"] == 105


def test_public_transport_options_without_network(monkeypatch):
    import httpx
    import websockets.asyncio.client

    class FakeConnect:
        def __init__(self, url, **options):
            assert url == "wss://fstream.binance.com/public/ws/btcusdt@depth@100ms"
            assert options["proxy"] is None
            assert options["open_timeout"] == 5
            assert options["max_size"] == 2 << 20

    monkeypatch.setattr(websockets.asyncio.client, "connect", FakeConnect)
    connection = witness._open_stream()
    error = ValueError("redirect")
    assert connection.process_redirect(error) is error

    def respond(request):
        assert request.method == "GET"
        assert str(request.url) == "https://fapi.binance.com/fapi/v1/depth?symbol=BTCUSDT&limit=1000"
        assert request.headers["accept-encoding"] == "identity"
        assert "x-mbx-apikey" not in request.headers and "authorization" not in request.headers
        return httpx.Response(200, stream=httpx.ByteStream(snapshot(101)))

    real_client = httpx.AsyncClient

    def client(**options):
        assert options == {"trust_env": False, "follow_redirects": False}
        return real_client(transport=httpx.MockTransport(respond), **options)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    assert asyncio.run(witness._fetch_snapshot()) == (200, snapshot(101))

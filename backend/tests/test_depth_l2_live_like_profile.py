from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import routes
from backend.recorder import depth_l2_reconstructor as l2
from backend.tests.test_depth_l2_reconstructor import _BASE_MS as BASE
from backend.tests.test_depth_l2_reconstructor import _raw_dirs, _write_checkpoints, _write_diffs
from backend.tests.test_depth_l2_report_gaps import marker


def write_books(root, start):
    diffs, checkpoints = _raw_dirs(root)
    bids = {300.0: 1.0, 100.0: 2.0, 200.0: 3.0}
    asks = {600.0: 4.0, 400.0: 5.0, 500.0: 6.0}
    _write_checkpoints(checkpoints, [
        dict(timestamp=start + 100, last_u=10, bids=bids, asks=asks),
        dict(timestamp=start + 500, last_u=20, bids=bids, asks=asks),
    ])
    _write_diffs(diffs, [
        dict(timestamp=start + 200, U=11, u=11, pu=10,
             bids={300.0: 0.0, 50.0: 7.0}, asks={400.0: 0.0, 350.0: 8.0}),
        dict(timestamp=start + 300, U=15, u=15, pu=14, bids={250.0: 9.0}, asks={}),
    ])
    marker(root, start, [(start + 300, start + 500, {})])


def test_projected_points_preserve_flags_and_heatmap(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "data"
    write_books(root, BASE)
    points = range(BASE, BASE + 701, 100)
    full = l2.DepthL2Reconstructor(root)
    full.load(BASE, BASE + 700)
    original = [full.reconstruct_book_at(t) for t in points]
    assert [b["gap"] for b in original] == [False, False, False, True, True, False, False, False]
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        before = client.get("/api/dom/depth-history", params={"end": BASE + 700})
        with l2.replay_depth_projection(root, 2):
            small = l2.DepthL2Reconstructor(root)
            small.load(BASE, BASE + 700)
            for t, book in zip(points, original):
                projected = small.reconstruct_book_at(t)
                expected = dict(book)
                for side in ("bids", "asks"):
                    expected[side] = dict(list(book[side].items())[:2])
                    assert list(projected[side].items()) == list(expected[side].items())
                assert projected == expected
                assert small.has_reference_boundary(t - 100, t) == full.has_reference_boundary(t - 100, t)
            assert small.iter_reconstructed_grid(BASE, BASE + 700, 100, 100) == (
                full.iter_reconstructed_grid(BASE, BASE + 700, 100, 100)
            )
            after = client.get("/api/dom/depth-history", params={"end": BASE + 700})
        assert after.status_code == before.status_code == 200
        assert before.json()["available"] is True
        assert after.json() == before.json()
    again = l2.DepthL2Reconstructor(root)
    again.load(BASE, BASE + 700)
    assert [again.reconstruct_book_at(t) for t in points] == original


def test_projection_exposes_dirty_hidden_blocks_and_resets(tmp_path):
    diff, ckpt = _raw_dirs(tmp_path)
    bids = {float(p): 1.0 for p in range(1, 1101)}
    asks = {float(p): 1.0 for p in range(2001, 3101)}
    _write_checkpoints(ckpt, [dict(timestamp=BASE, last_u=10, bids=bids, asks=asks)])
    _write_diffs(diff, [
        dict(timestamp=BASE + 100, U=11, u=11, pu=10,
             bids={500.0: 7.0, 500.5: 8.0}, asks={2600.0: 9.0, 2599.5: 10.0}),
        dict(timestamp=BASE + 200, U=12, u=12, pu=11,
             bids={p: 0.0 for p in bids if p > 500}, asks={p: 0.0 for p in asks if p < 2600}),
    ])
    full = l2.DepthL2Reconstructor(tmp_path)
    full.load(BASE, BASE + 200)
    with l2.replay_depth_projection(tmp_path, 2):
        small = l2.DepthL2Reconstructor(tmp_path)
        small.load(BASE, BASE + 200)
        for t in (BASE, BASE + 100, BASE + 200, BASE, BASE + 200):
            projected = small.reconstruct_book_at(t)
            book = full.reconstruct_book_at(t)
            for side in ("bids", "asks"):
                assert list(projected[side].items()) == list(book[side].items())[:2]
        assert projected["bids"] == {500.5: 8.0, 500.0: 7.0}
        assert projected["asks"] == {2599.5: 10.0, 2600.0: 9.0}
        small.load(BASE, BASE + 100)
        assert small.reconstruct_book_at(BASE + 100)["bids"] == {1100.0: 1.0, 1099.0: 1.0}
    default = l2.DepthL2Reconstructor(tmp_path)
    default.load(BASE, BASE + 200)
    assert default.reconstruct_book_at(BASE + 200) == full.reconstruct_book_at(BASE + 200)
    assert len(default.reconstruct_book_at(BASE + 200)["bids"]) == 501

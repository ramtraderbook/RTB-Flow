from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

@pytest.fixture
def depth_l2_providers():
    from backend.recorder import depth_l2_providers

    return depth_l2_providers


@pytest.fixture
def roots(tmp_path, monkeypatch, depth_l2_providers):
    monkeypatch.setattr(depth_l2_providers, "_REPO_ROOT", tmp_path)
    live = tmp_path / "data"
    history = tmp_path / "results/data-recovery/historical/cryptohftdata"
    live.mkdir()
    history.mkdir(parents=True)
    return live, history


@pytest.mark.parametrize(("label", "index", "fidelity"), [
    ("live", 0, "native"), ("cryptohftdata", 1, "uncertified"),
])
def test_resolve_allowlisted_provider(roots, label, index, fidelity, depth_l2_providers):
    root, provenance = depth_l2_providers.resolve(label)
    assert root == roots[index].resolve()
    assert provenance == {"provider": label, "root": str(root), "fidelity": fidelity}


@pytest.mark.parametrize("label", ["unknown", "../data", "CryptoHFTData"])
def test_resolve_rejects_unknown_provider(roots, label, depth_l2_providers):
    with pytest.raises(ValueError, match="Unknown raw-L2 depth provider"):
        depth_l2_providers.resolve(label)


def test_resolve_rejects_missing_root(roots, tmp_path, monkeypatch, depth_l2_providers):
    other = tmp_path / "other"
    (other / "data").mkdir(parents=True)
    monkeypatch.setattr(depth_l2_providers, "_REPO_ROOT", other)
    with pytest.raises(ValueError, match="Missing raw-L2 depth provider root"):
        depth_l2_providers.resolve("cryptohftdata")


@pytest.mark.parametrize("relative", ["data", "data/from-history", "."])
def test_resolve_rejects_equal_or_nested_roots(roots, tmp_path, monkeypatch, relative, depth_l2_providers):
    (tmp_path / relative).mkdir(exist_ok=True)
    monkeypatch.setattr(depth_l2_providers, "_HISTORY_RELATIVE", Path(relative))
    with pytest.raises(ValueError, match="Raw-L2 depth provider roots overlap"):
        depth_l2_providers.resolve("cryptohftdata")


@pytest.mark.parametrize(("relative", "mode", "attrs"), [
    ("", stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT),
    ("", stat.S_IFLNK, 0),
    ("..", stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT),
])
def test_resolve_rejects_symlink_or_reparse_component(roots, monkeypatch, relative, mode, attrs, depth_l2_providers):
    _, history = roots
    flagged = history if not relative else history.parent
    lstat = Path.lstat

    def flagged_lstat(path):
        if path == flagged:
            return SimpleNamespace(st_mode=mode, st_file_attributes=attrs)
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", flagged_lstat)
    with pytest.raises(ValueError, match="Symlink or reparse point in raw-L2 depth provider root"):
        depth_l2_providers.resolve("cryptohftdata")


@pytest.mark.parametrize("relative", [
    "btcusdt", "btcusdt/depth_l2_raw", "btcusdt/depth_l2_raw/diff",
    "btcusdt/depth_l2_raw/checkpoint", "btcusdt/depth_l2_raw/reports",
])
def test_resolve_rejects_junction_to_peer_raw_data(roots, relative, depth_l2_providers):
    winapi = pytest.importorskip("_winapi")
    live, history = roots
    source = live / relative
    source.mkdir(parents=True)
    (source / "sentinel").write_bytes(b"live")
    junction = history / relative
    junction.parent.mkdir(parents=True, exist_ok=True)
    winapi.CreateJunction(str(source.resolve()), str(junction))
    try:
        assert (junction / "sentinel").read_bytes() == b"live"
        with pytest.raises(ValueError, match="Symlink or reparse point"):
            depth_l2_providers.resolve("cryptohftdata")
    finally:
        junction.rmdir()
    assert (source / "sentinel").read_bytes() == b"live"


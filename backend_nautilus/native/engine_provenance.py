"""Identity of the selected indicator engine and its Rust inputs."""
from hashlib import sha256
from pathlib import Path


ENGINE_DIR = Path(__file__).resolve().parent / "engine"


def source_sha256(engine_dir: Path = ENGINE_DIR) -> str:
    """Hash framed relative paths and LF-normalized Rust crate inputs."""
    engine_dir = Path(engine_dir)
    files = [engine_dir / "Cargo.toml", engine_dir / "Cargo.lock"]
    files.extend(path for path in (engine_dir / "src").rglob("*") if path.is_file())
    digest = sha256()
    for path in sorted(files, key=lambda p: p.relative_to(engine_dir).as_posix()):
        name = path.relative_to(engine_dir).as_posix().encode("utf-8")
        data = path.read_bytes().replace(b"\r\n", b"\n")
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def engine_provenance() -> dict[str, str]:
    """Resolve the same selection used by the actor planner."""
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    selected = native_engine_selection()
    if not selected:
        return {"selection": "python", "artifact_sha256": "python"}
    from backend_nautilus.native.engine_native import PINNED_SHA256, load_native
    load_native(PINNED_SHA256)
    return {"selection": ",".join(sorted(selected)), "artifact_sha256": PINNED_SHA256}

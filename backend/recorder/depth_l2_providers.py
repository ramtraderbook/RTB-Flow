"""Allowlisted, read-only raw-L2 sources for Replay Nautilus."""

from pathlib import Path
import stat

_REPO_ROOT = Path(__file__).absolute().parents[2]
_HISTORY_RELATIVE = Path("results/data-recovery/historical/cryptohftdata")
_RAW_RELATIVE = Path("btcusdt/depth_l2_raw")
PROVIDER_LABELS = ("live", "cryptohftdata")
DEPTH_PROFILES = ("full", "live-like")
DEFAULT_DEPTH_LEVELS = 2_000
MAX_DEPTH_LEVELS = 100_000
LIVE_LIKE_DEPTH_LABEL = "depth live-like top-N (approximation)"


def depth_profile_metadata(profile: str | None, levels: int | None) -> dict:
    """Describe explicit selections only; omission preserves existing artifacts."""
    if profile is None:
        return {}
    if profile == "full":
        return {"depth_profile": profile, "depth_levels": None}
    return {
        "depth_profile": profile,
        "depth_levels": DEFAULT_DEPTH_LEVELS if levels is None else levels,
        "depth_profile_label": LIVE_LIKE_DEPTH_LABEL,
    }


def _roots() -> dict[str, Path]:
    return {"live": _REPO_ROOT / "data", "cryptohftdata": _REPO_ROOT / _HISTORY_RELATIVE}


def _raw_paths(root: Path) -> tuple[Path, ...]:
    raw = root / _RAW_RELATIVE
    return (raw, raw / "diff", raw / "checkpoint", raw / "reports")


def _check_directory(path: Path, *, missing_ok: bool = False) -> None:
    # lstat must precede resolve: resolving first would hide a junction or link.
    try:
        info = path.lstat()
    except FileNotFoundError:
        if not missing_ok:
            raise
        return
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(f"Symlink or reparse point in raw-L2 depth provider root: {path}")
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"Raw-L2 depth provider path is not a directory: {path}")


def resolve(label: str) -> tuple[Path, dict[str, str]]:
    """Resolve an explicitly selected source without creating or merging roots."""
    roots = _roots()
    if label not in roots:
        raise ValueError(f"Unknown raw-L2 depth provider: {label!r}")

    selected = roots[label]
    peer = roots["live" if label == "cryptohftdata" else "cryptohftdata"]
    try:
        component = _REPO_ROOT
        for part in ("", *selected.relative_to(_REPO_ROOT).parts):
            component /= part
            _check_directory(component)
        root = selected.resolve(strict=True)
        other = peer.resolve()
        if root.is_relative_to(other) or other.is_relative_to(root):
            raise ValueError(f"Raw-L2 depth provider roots overlap: {root} and {other}")

        # Keep the loader's no-data behavior for absent raw directories, but
        # do not let an existing feed component redirect into a different tree.
        for path in (selected / _RAW_RELATIVE.parent, *_raw_paths(selected)):
            _check_directory(path, missing_ok=True)
            effective = path.resolve()
            if not effective.is_relative_to(root) or effective.is_relative_to(other):
                raise ValueError(f"Raw-L2 depth provider path escapes its root: {path} -> {effective}")
    except FileNotFoundError as exc:
        raise ValueError(f"Missing raw-L2 depth provider root: {selected}") from exc
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"Cannot resolve raw-L2 depth provider root: {selected}: {exc}") from exc

    return root, {
        "provider": label,
        "root": str(root),
        "fidelity": "uncertified" if label == "cryptohftdata" else "native",
    }


def require_external_output(output: str | Path) -> None:
    """Protect the historical archive and the live raw-L2 tree from Replay writes."""
    roots = _roots()
    protected = (roots["cryptohftdata"], roots["live"] / _RAW_RELATIVE)
    try:
        target = Path(output).resolve()
        if any(target.is_relative_to(path.resolve()) for path in protected):
            raise ValueError(f"--output must be outside raw-L2 depth providers: {target}")
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"Cannot resolve raw-L2 output destination {output}: {exc}") from exc

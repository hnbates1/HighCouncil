"""SQLite file permissions for local debate state.

New database files are owner read/write only (mode 0600). A directory created
for a database is owner-access only (mode 0700). An existing directory is left
as it was. Symlinks are refused so chmod and writes cannot be redirected.
"""

import errno
import os
import stat
from pathlib import Path

_SIDECARS = ("-journal", "-wal", "-shm")


def sqlite_path_from_url(url: str) -> str | None:
    """Return the filesystem path for a SQLAlchemy SQLite URL, or None for memory."""

    prefix = "sqlite:///"
    if not url.startswith(prefix):
        return None
    path = url[len(prefix) :].split("?", 1)[0]
    if path in {"", ":memory:"} or path.startswith("file:"):
        return None
    return path


def prepare_sqlite_file(path: str) -> None:
    """Create ``path`` as a private regular file, including a private parent if needed."""

    if path == ":memory:":
        return
    target = Path(path)
    _ensure_parent(target)
    _open_private(target)
    tighten_sqlite_file(target)


def tighten_sqlite_file(path: Path) -> None:
    """Force mode 0600 on a database and any SQLite sidecar files."""

    if path.is_symlink():
        raise OSError(f"refusing to chmod symlink database path: {path}")
    if path.exists():
        os.chmod(path, 0o600)
    for suffix in _SIDECARS:
        sidecar = Path(str(path) + suffix)
        if sidecar.is_symlink():
            raise OSError(f"refusing to chmod symlink database sidecar: {sidecar}")
        if sidecar.is_file():
            os.chmod(sidecar, 0o600)


def _ensure_parent(target: Path) -> None:
    parent = target.parent
    if parent == Path("."):
        return
    if parent.is_symlink():
        raise OSError(f"refusing to open a database under a symlink directory: {parent}")
    if parent.exists():
        if not parent.is_dir():
            raise OSError(f"database parent is not a directory: {parent}")
        return
    missing: list[Path] = []
    current = parent
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    parent.mkdir(parents=True, exist_ok=True)
    for directory in missing:
        if directory.is_symlink() or not directory.is_dir():
            raise OSError(f"refusing to use a symlink directory: {directory}")
        os.chmod(directory, 0o700)


def _open_private(target: Path) -> None:
    if target.is_symlink():
        raise OSError(f"refusing to open symlink database path: {target}")
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(target, flags, 0o600)
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.EEXIST}:
            raise OSError(f"refusing to open symlink database path: {target}") from exc
        raise
    else:
        os.close(fd)
    os.chmod(target, 0o600)
    mode = target.stat().st_mode
    if not stat.S_ISREG(mode) or (mode & 0o777) != 0o600:
        raise OSError(f"database file {target} is not a private regular file")

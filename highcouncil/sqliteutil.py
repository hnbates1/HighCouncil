"""SQLite file permissions for local debate state.

On POSIX, including macOS, a new database file is mode 0600 and a directory
created for it is mode 0700. On Windows the same calls set a protected DACL
that grants full control only to the current user. An existing directory is
left as it was. Symlinks and other reparse points are refused. If the privacy
check cannot be applied or does not stick, opening the file fails closed.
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


def sqlite_url_for_path(path: str | Path) -> str:
    """Build a SQLite URL with forward slashes, without following a symlink."""

    absolute = Path(path).expanduser().absolute()
    return "sqlite:///" + absolute.as_posix()


def normalize_sqlite_url(url: str) -> str:
    """Rewrite a file URL so Windows backslashes are not part of the connection string."""

    path = sqlite_path_from_url(url)
    if path is None:
        return url
    return sqlite_url_for_path(path)


def prepare_sqlite_file(path: str) -> None:
    """Create ``path`` as a private regular file, including a private parent if needed."""

    if path == ":memory:":
        return
    target = Path(path)
    _ensure_parent(target)
    _open_private(target)
    tighten_sqlite_file(target)


def tighten_sqlite_file(path: Path) -> None:
    """Make a database and any SQLite sidecar files private to the current user."""

    if _is_link(path):
        raise OSError(f"refusing to chmod symlink database path: {path}")
    if path.exists():
        _make_private_file(path)
    for suffix in _SIDECARS:
        sidecar = Path(str(path) + suffix)
        if _is_link(sidecar):
            raise OSError(f"refusing to chmod symlink database sidecar: {sidecar}")
        if sidecar.is_file():
            _make_private_file(sidecar)


def _ensure_parent(target: Path) -> None:
    parent = target.parent
    if parent == Path("."):
        return
    if _is_link(parent):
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
        if _is_link(directory) or not directory.is_dir():
            raise OSError(f"refusing to use a symlink directory: {directory}")
        _make_private_dir(directory)


def _open_private(target: Path) -> None:
    if os.name == "nt":
        _open_private_windows(target)
        return
    _open_private_posix(target)


def _open_private_posix(target: Path) -> None:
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


def _open_private_windows(target: Path) -> None:
    from highcouncil.windows_acl import is_reparse_point, make_private

    if is_reparse_point(target):
        raise OSError(f"refusing to open symlink database path: {target}")
    if not target.exists():
        fd = os.open(target, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
    if is_reparse_point(target) or not target.is_file():
        raise OSError(f"database file {target} is not a private regular file")
    make_private(target, is_dir=False)


def _make_private_file(path: Path) -> None:
    if os.name == "nt":
        from highcouncil.windows_acl import make_private

        make_private(path, is_dir=False)
        return
    os.chmod(path, 0o600)


def _make_private_dir(directory: Path) -> None:
    if os.name == "nt":
        from highcouncil.windows_acl import make_private

        make_private(directory, is_dir=True)
        return
    os.chmod(directory, 0o700)


def _is_link(path: Path) -> bool:
    if os.name == "nt":
        from highcouncil.windows_acl import is_reparse_point

        return is_reparse_point(path)
    return path.is_symlink()

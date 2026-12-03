"""Debate database privacy, with a real check on each platform."""

import os
from pathlib import Path

import pytest

from highcouncil.sqliteutil import sqlite_url_for_path
from highcouncil.store import DebateStore

_POSIX = "POSIX mode bits are the privacy check on Unix and macOS"
_WINDOWS = "NTFS DACLs are the privacy check on Windows"


@pytest.mark.skipif(os.name != "posix", reason=_POSIX)
def test_debate_database_is_owner_only_even_with_a_permissive_umask(tmp_path: Path):
    previous = os.umask(0)
    try:
        path = tmp_path / "nested" / "debate.db"
        store = DebateStore(sqlite_url_for_path(path))
        store.engine.dispose()
    finally:
        os.umask(previous)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.skipif(os.name != "posix", reason=_POSIX)
def test_existing_debate_directory_mode_is_left_alone(tmp_path: Path):
    parent = tmp_path / "shared"
    parent.mkdir()
    os.chmod(parent, 0o755)
    path = parent / "debate.db"
    store = DebateStore(sqlite_url_for_path(path))
    store.engine.dispose()
    assert parent.stat().st_mode & 0o777 == 0o755
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name != "nt", reason=_WINDOWS)
def test_debate_database_dacl_is_private_and_everyone_is_removed(tmp_path: Path):
    from highcouncil.windows_acl import allow_sid_strings, assert_private, grant_extra_allow

    parent = tmp_path / "nested"
    path = parent / "debate.db"
    store = DebateStore(sqlite_url_for_path(path))
    store.engine.dispose()
    assert_private(path, is_dir=False)
    assert_private(parent, is_dir=True)
    grant_extra_allow(path, "S-1-1-0", is_dir=False)
    assert "S-1-1-0" in allow_sid_strings(path)
    store = DebateStore(sqlite_url_for_path(path))
    store.engine.dispose()
    assert "S-1-1-0" not in allow_sid_strings(path)
    assert_private(path, is_dir=False)


@pytest.mark.skipif(os.name != "nt", reason=_WINDOWS)
def test_existing_debate_directory_acl_is_left_alone(tmp_path: Path):
    from highcouncil.windows_acl import allow_sid_strings, assert_private, grant_extra_allow

    parent = tmp_path / "shared"
    parent.mkdir()
    grant_extra_allow(parent, "S-1-1-0", is_dir=True)
    before = allow_sid_strings(parent)
    assert "S-1-1-0" in before
    path = parent / "debate.db"
    store = DebateStore(sqlite_url_for_path(path))
    store.engine.dispose()
    assert allow_sid_strings(parent) == before
    assert_private(path, is_dir=False)


def test_sqlite_url_uses_forward_slashes(tmp_path: Path):
    url = sqlite_url_for_path(tmp_path / "debate.db")
    assert "\\" not in url
    assert url.startswith("sqlite:///")
    store = DebateStore(url)
    store.engine.dispose()
    assert (tmp_path / "debate.db").is_file()


@pytest.mark.skipif(os.name != "nt", reason="backslash paths are a Windows path form")
def test_backslash_sqlite_url_still_opens(tmp_path: Path):
    path = tmp_path / "debate.db"
    raw = "sqlite:///" + str(path)
    assert "\\" in raw
    store = DebateStore(raw)
    store.engine.dispose()
    assert path.is_file()

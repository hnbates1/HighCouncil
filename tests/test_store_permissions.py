"""The debate database is not left world-readable."""

import os
from pathlib import Path

from highcouncil.store import DebateStore


def test_debate_database_is_owner_only_even_with_a_permissive_umask(tmp_path: Path):
    previous = os.umask(0)
    try:
        path = tmp_path / "nested" / "debate.db"
        store = DebateStore(f"sqlite:///{path}")
        store.engine.dispose()
    finally:
        os.umask(previous)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700


def test_existing_debate_directory_mode_is_left_alone(tmp_path: Path):
    parent = tmp_path / "shared"
    parent.mkdir()
    os.chmod(parent, 0o755)
    path = parent / "debate.db"
    store = DebateStore(f"sqlite:///{path}")
    store.engine.dispose()
    assert parent.stat().st_mode & 0o777 == 0o755
    assert path.stat().st_mode & 0o777 == 0o600
